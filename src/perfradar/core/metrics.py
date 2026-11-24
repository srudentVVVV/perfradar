"""Evaluation metrics for detection and ranking (plan §4.3)."""

from __future__ import annotations

import math
from collections.abc import Iterable, Sequence
from dataclasses import asdict, dataclass

import numpy as np

# ---------------------------------------------------------------- detection


@dataclass
class DetectionCounts:
    tp: int = 0
    fp: int = 0
    fn: int = 0
    n_points: int = 0
    delays: list[int] | None = None

    def __post_init__(self) -> None:
        if self.delays is None:
            self.delays = []

    def __iadd__(self, o: DetectionCounts) -> DetectionCounts:
        self.tp += o.tp
        self.fp += o.fp
        self.fn += o.fn
        self.n_points += o.n_points
        self.delays.extend(o.delays)
        return self

    @property
    def precision(self) -> float:
        return self.tp / (self.tp + self.fp) if self.tp + self.fp else 0.0

    @property
    def recall(self) -> float:
        return self.tp / (self.tp + self.fn) if self.tp + self.fn else 0.0

    @property
    def f1(self) -> float:
        p, r = self.precision, self.recall
        return 2 * p * r / (p + r) if p + r else 0.0

    def summary(self) -> dict[str, float]:
        d = self.delays
        return {
            "tp": self.tp,
            "fp": self.fp,
            "fn": self.fn,
            "precision": self.precision,
            "recall": self.recall,
            "f1": self.f1,
            "delay_median": float(np.median(d)) if d else math.nan,
            "delay_mean": float(np.mean(d)) if d else math.nan,
            "fp_per_1000": 1000 * self.fp / self.n_points if self.n_points else 0.0,
        }


def match_alerts(
    alarms: Sequence[int], truth: Sequence[int], margin: int = 5, n_points: int = 0
) -> DetectionCounts:
    """Greedy matching: alarm a is TP if c <= a <= c + margin for an unmatched truth c.

    Alarms are processed in increasing time; each takes the earliest unmatched eligible c.
    """
    truth_sorted = sorted(set(truth))
    used = [False] * len(truth_sorted)
    tp = fp = 0
    delays: list[int] = []
    for a in sorted(alarms):
        hit = None
        for i, c in enumerate(truth_sorted):
            if not used[i] and c <= a <= c + margin:
                hit = i
                break
        if hit is None:
            fp += 1
        else:
            used[hit] = True
            tp += 1
            delays.append(a - truth_sorted[hit])
    fn = used.count(False)
    return DetectionCounts(tp=tp, fp=fp, fn=fn, n_points=n_points, delays=delays)


def evaluate_detection(
    per_series: Iterable[tuple[Sequence[int], Sequence[int], int]], margin: int = 5
) -> dict[str, dict[str, float]]:
    """per_series: (alarm indices, truth indices, n_points). Returns micro and macro averages."""
    micro = DetectionCounts()
    macro_p, macro_r, macro_f = [], [], []
    for alarms, truth, n in per_series:
        c = match_alerts(alarms, truth, margin, n)
        micro += c
        # macro: series without truth and without alarms are perfect (P=R=F1=1)
        if not truth and not alarms:
            p = r = f = 1.0
        else:
            p = c.precision if alarms else (1.0 if not truth else 0.0)
            r = c.recall if truth else 1.0
            f = 2 * p * r / (p + r) if p + r else 0.0
        macro_p.append(p)
        macro_r.append(r)
        macro_f.append(f)
    macro = {
        "precision": float(np.mean(macro_p)) if macro_p else 0.0,
        "recall": float(np.mean(macro_r)) if macro_r else 0.0,
        "f1": float(np.mean(macro_f)) if macro_f else 0.0,
    }
    return {"micro": micro.summary(), "macro": macro}


def consensus_points(
    annotations: dict[str, Sequence[int]], tolerance: int = 2, min_agree: int | None = None
) -> list[int]:
    """Merge points of several annotators: cluster points within ±tolerance (single linkage),
    keep clusters supported by >= ceil(n/2) distinct annotators; return the cluster median."""
    n_ann = len(annotations)
    if n_ann == 0:
        return []
    need = min_agree if min_agree is not None else math.ceil(n_ann / 2)
    pts = sorted((int(p), a) for a, ps in annotations.items() for p in ps)
    clusters: list[list[tuple[int, str]]] = []
    for p, a in pts:
        if clusters and p - clusters[-1][-1][0] <= tolerance:
            clusters[-1].append((p, a))
        else:
            clusters.append([(p, a)])
    out = []
    for cl in clusters:
        if len({a for _, a in cl}) >= need:
            out.append(int(np.median([p for p, _ in cl])))
    return out


def tcpd_f1(
    annotations: dict[str, Sequence[int]], predictions: Sequence[int], margin: int = 5
) -> dict[str, float]:
    """F1 as in TCPDBench (van den Burg & Williams, 2020): index 0 counts as a change point in
    every set; precision vs the union of annotations, recall averaged over annotators;
    symmetric margin and one-to-one matching."""

    def true_pos(truth: set[int], pred: set[int]) -> set[int]:
        pred = set(pred)
        tp = set()
        for t in sorted(truth):
            close = sorted((abs(t - x), x) for x in pred if abs(t - x) <= margin)
            if close:
                x = close[0][1]
                tp.add(t)
                pred.discard(x)
        return tp

    pred = set(int(p) for p in predictions) | {0}
    sets = {a: set(int(p) for p in ps) | {0} for a, ps in annotations.items()}
    union = set().union(*sets.values()) if sets else {0}
    precision = len(true_pos(union, pred)) / len(pred)
    recall = (
        float(np.mean([len(true_pos(s, pred)) / len(s) for s in sets.values()])) if sets else 0.0
    )
    f1 = 2 * precision * recall / (precision + recall) if precision + recall else 0.0
    return {"precision": precision, "recall": recall, "f1": f1}


# ---------------------------------------------------------------- ranking


@dataclass
class RankingSummary:
    n: int
    top1: float
    top3: float
    top5: float
    mrr: float
    mean_candidates: float

    def to_dict(self) -> dict[str, float]:
        return asdict(self)


def evaluate_ranking(ranks: Sequence[int | None], n_candidates: Sequence[int]) -> RankingSummary:
    """ranks: 1-based rank of the true culprit per alert (None = culprit not among candidates)."""
    n = len(ranks)
    if n == 0:
        return RankingSummary(0, 0, 0, 0, 0, 0)

    def top(k: int) -> float:
        return sum(1 for r in ranks if r is not None and r <= k) / n

    mrr = sum(1.0 / r for r in ranks if r) / n
    return RankingSummary(
        n=n,
        top1=top(1),
        top3=top(3),
        top5=top(5),
        mrr=mrr,
        mean_candidates=float(np.mean(n_candidates)) if n_candidates else 0.0,
    )
