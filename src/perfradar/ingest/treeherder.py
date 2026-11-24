"""Treeherder REST + hg.mozilla.org clients (plan §6.3). All responses are cached in SQLite.

Known pitfall: the alert-summary endpoint silently ignores ``?revision=`` / ``?push_id=``
filters; filter by ``?id=`` only. The push endpoint does honour ``id__gt`` / ``id__lte``.
"""

from __future__ import annotations

import logging
import re
from datetime import UTC, datetime

from perfradar.core.features import added_lines
from perfradar.ingest.http import CachedClient
from perfradar.models import Commit

log = logging.getLogger(__name__)

TH = "https://treeherder.mozilla.org/api"
HG_PATHS = {
    "autoland": "integration/autoland",
    "mozilla-central": "mozilla-central",
    "mozilla-beta": "releases/mozilla-beta",
    "mozilla-release": "releases/mozilla-release",
}
BUG_RE = re.compile(r"\bbug\s*[#:]?\s*(\d{4,8})", re.IGNORECASE)


def bug_ids(message: str) -> list[int]:
    """Bug numbers mentioned in the first line of a commit message."""
    first = (message or "").splitlines()[0] if message else ""
    return [int(b) for b in BUG_RE.findall(first)]


class Treeherder:
    def __init__(self, client: CachedClient) -> None:
        self.c = client

    def alert_summary(self, summary_id: int) -> dict | None:
        j = self.c.get_json(f"{TH}/performance/alertsummary/?id={summary_id}")
        res = (j or {}).get("results") or []
        return res[0] if res else None

    def pushes(self, repo: str, id_gt: int, id_lte: int, page: int = 200) -> list[dict]:
        """Pushes with id in (id_gt, id_lte], oldest first."""
        out: list[dict] = []
        lo = id_gt
        while True:
            url = f"{TH}/project/{repo}/push/?id__gt={lo}&id__lte={id_lte}&count={page}"
            j = self.c.get_json(url)
            res = (j or {}).get("results") or []
            out.extend(res)
            if len(res) < page:
                break
            lo = max(p["id"] for p in res)
        uniq = {p["id"]: p for p in out}
        return [uniq[k] for k in sorted(uniq)]

    def commit_details(self, repo: str, rev: str) -> Commit | None:
        """Files, line counts and added text from hg ``raw-rev`` (no clone needed)."""
        path = HG_PATHS.get(repo)
        if not path:
            return None
        status, text = self.c.get_text(f"https://hg.mozilla.org/{path}/raw-rev/{rev}")
        if status != 200:
            return None
        return parse_raw_rev(text, rev, repo)

    def prefetch(self, repo: str, revs: list[str], workers: int = 4) -> None:
        """Fetch hg raw-revs concurrently into the cache (the client keeps <= ~2 req/s)."""
        from concurrent.futures import ThreadPoolExecutor

        with ThreadPoolExecutor(workers) as ex:
            list(ex.map(lambda r: self.commit_details(repo, r), revs))

    def push_commits(self, repo: str, push: dict, details: bool = True) -> list[Commit]:
        ts = datetime.fromtimestamp(push["push_timestamp"], tz=UTC)
        commits = []
        revs = [r["revision"] for r in push.get("revisions") or []]
        if details and len(revs) > 1:
            self.prefetch(repo, revs)
        # Treeherder lists the newest revision first; keep chronological order
        for r in reversed(push.get("revisions") or []):
            c = self.commit_details(repo, r["revision"]) if details else None
            if c is None:
                c = Commit(hash=r["revision"], message=r.get("comments", ""), repo=repo)
            c.author = c.author or r.get("author", "")
            c.revision = str(push["id"])
            c.timestamp = c.timestamp or ts
            c.message = c.message or r.get("comments", "")
            commits.append(c)
        return commits


def parse_raw_rev(text: str, rev: str, repo: str | None = None) -> Commit:
    header, _, diff = text.partition("\ndiff ")
    diff = "diff " + diff if diff else ""
    author = ""
    ts = None
    msg_lines: list[str] = []
    for line in header.splitlines():
        if line.startswith("# User "):
            author = line[7:].strip()
        elif line.startswith("# Date "):
            try:
                ts = datetime.fromtimestamp(float(line[7:].split()[0]), tz=UTC)
            except ValueError:
                ts = None
        elif line.startswith("#"):
            continue
        else:
            msg_lines.append(line)
    files = []
    for line in diff.splitlines():
        if line.startswith("diff --git a/"):
            parts = line.split(" b/", 1)
            if len(parts) == 2:
                files.append(parts[1].strip())
    add, dele, added_text = added_lines(diff)
    return Commit(
        hash=rev,
        timestamp=ts,
        author=author,
        message="\n".join(msg_lines).strip(),
        files=files,
        lines_added=add,
        lines_deleted=dele,
        added_lines_text=added_text,
        repo=repo,
    )
