"""Commit risk features T, F, H, D (plan §4.2). All features are in [0, 1]."""

from __future__ import annotations

import math
import re
from bisect import bisect_left
from collections import defaultdict
from collections.abc import Iterable
from dataclasses import dataclass, field
from datetime import datetime

from perfradar.config import RankerConfig
from perfradar.models import Commit

FEATURES = ("T", "F", "H", "D")


class FileHistory:
    """Per-file change and culprit counts that can be queried *as of* a moment in time.

    ``chg(f, before)`` counts commits touching f with timestamp < before;
    ``reg(f, before)`` counts culprit commits touching f that were *known* before ``before``
    (``known_at`` = time the regression was identified, defaults to the commit time).
    Using only data before the alert prevents leakage of future information into H.
    """

    def __init__(self) -> None:
        self._chg: dict[str, list[float]] = defaultdict(list)
        self._reg: dict[str, list[float]] = defaultdict(list)
        self._sorted = True

    @staticmethod
    def _ts(d: datetime | None) -> float:
        return d.timestamp() if d else float("-inf")

    def add_commits(self, commits: Iterable[Commit]) -> None:
        seen = set()
        for c in commits:
            if c.hash in seen:
                continue
            seen.add(c.hash)
            for f in set(c.files):
                self._chg[f].append(self._ts(c.timestamp))
        self._sorted = False

    def add_culprit(self, commit: Commit, known_at: datetime | None = None) -> None:
        t = self._ts(known_at or commit.timestamp)
        for f in set(commit.files):
            self._reg[f].append(t)
        self._sorted = False

    def _sort(self) -> None:
        if not self._sorted:
            for d in (self._chg, self._reg):
                for v in d.values():
                    v.sort()
            self._sorted = True

    def chg(self, f: str, before: datetime | None) -> int:
        self._sort()
        return bisect_left(self._chg.get(f, []), self._ts(before) if before else float("inf"))

    def reg(self, f: str, before: datetime | None) -> int:
        self._sort()
        return bisect_left(self._reg.get(f, []), self._ts(before) if before else float("inf"))


@dataclass
class RankingContext:
    """Everything needed to score candidates of one alert."""

    tau: int
    candidates: list[Commit]
    positions: dict[str, int]  # commit hash -> index of the revision/point it belongs to
    component_prefixes: list[str] | None = None
    history: FileHistory | None = None
    as_of: datetime | None = None  # alert moment; H uses only history strictly before it
    meta: dict = field(default_factory=dict)


class FeatureExtractor:
    def __init__(self, cfg: RankerConfig | None = None) -> None:
        self.cfg = cfg or RankerConfig()
        self.patterns = [re.compile(p) for ps in self.cfg.risky_patterns.values() for p in ps]

    def temporal(self, c: Commit, ctx: RankingContext) -> float:
        pos = ctx.positions.get(c.hash)
        if pos is None:
            return 0.0
        return math.exp(-abs(pos - ctx.tau) / self.cfg.theta)

    def structural(self, c: Commit, ctx: RankingContext) -> float:
        if not ctx.component_prefixes:
            return self.cfg.neutral_f
        if not c.files:
            return 0.0
        hits = sum(1 for f in c.files if any(f.startswith(p) for p in ctx.component_prefixes))
        return hits / len(c.files)

    def historical(self, c: Commit, ctx: RankingContext) -> float:
        if not c.files or ctx.history is None:
            return 0.5  # prior (0 + 1) / (0 + 2)
        h = ctx.history
        before = ctx.as_of
        return max((h.reg(f, before) + 1) / (h.chg(f, before) + 2) for f in set(c.files))

    def risky_hits(self, c: Commit) -> int:
        text = c.added_lines_text or ""
        return sum(len(p.findall(text)) for p in self.patterns) if text else 0

    def change(self, c: Commit) -> float:
        size = min(1.0, math.log1p(c.lines_added + c.lines_deleted) / math.log1p(2000))
        spread = min(1.0, len(set(c.files)) / 20)
        patterns = min(1.0, self.risky_hits(c) / 5)
        return 0.4 * size + 0.2 * spread + 0.4 * patterns

    def extract(self, c: Commit, ctx: RankingContext) -> dict[str, float]:
        return {
            "T": self.temporal(c, ctx),
            "F": self.structural(c, ctx),
            "H": self.historical(c, ctx),
            "D": self.change(c),
        }


def size_score(c: Commit) -> float:
    return min(1.0, math.log1p(c.lines_added + c.lines_deleted) / math.log1p(2000))


def added_lines(diff_text: str, max_chars: int = 50_000) -> tuple[int, int, str]:
    """Parse a unified diff: (lines_added, lines_deleted, text of added lines, truncated)."""
    add = dele = 0
    buf: list[str] = []
    size = 0
    for line in diff_text.splitlines():
        if line.startswith("+++") or line.startswith("---"):
            continue
        if line.startswith("+"):
            add += 1
            if size < max_chars:
                buf.append(line[1:])
                size += len(line)
        elif line.startswith("-"):
            dele += 1
    return add, dele, "\n".join(buf)[:max_chars]
