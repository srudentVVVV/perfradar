"""Perfherder-style t-test detector (plan §5.1).

Ported from mozilla/REALISE-Performance
``prediction_generation/execs/python/cpdbench_mozilla_rep.py`` (MIT), which reproduces
Treeherder's ``perfalert``. Each point is treated as its own revision (the annotated Mozilla
series have unique timestamps). Defaults are Treeherder's: min_back_window=12,
max_back_window=24, fore_window=12, t_threshold=7, alert_threshold=2 (% change).
The REALISE tuning grid is min_back {12,18,24}, max_back {24,36,48}, fore {3,6,12},
t_threshold {5,7,9}, alert_threshold {1,2,3}.

Online semantics: the decision at index i needs ``fore_window`` values starting at i, so the
alarm is raised at ``t_alarm = i + fore_window - 1``.
"""

from __future__ import annotations

import numpy as np

from perfradar.models import Alert

GRID = {
    "min_back_window": [12, 18, 24],
    "max_back_window": [24, 36, 48],
    "fore_window": [3, 6, 12],
    "t_threshold": [5, 7, 9],
    "alert_threshold": [1, 2, 3],
}


def _weighted_stats(vals: np.ndarray, linear: bool) -> tuple[float, int, float]:
    n = len(vals)
    if n == 0:
        return 0.0, 0, 0.0
    w = (n - np.arange(n)) / n if linear else np.ones(n)
    avg = float((vals * w).sum() / w.sum())
    var = float(((vals - avg) ** 2).sum() / (n - 1)) if n > 1 else 0.0
    return avg, n, var


def _calc_t(back: np.ndarray, fore: np.ndarray) -> float:
    """Welch-like t of Treeherder with linear weights; ``back`` ordered nearest-first."""
    if len(back) == 0 or len(fore) == 0:
        return 0.0
    a1, n1, v1 = _weighted_stats(back, True)
    a2, n2, v2 = _weighted_stats(fore, True)
    d = a2 - a1
    if d == 0:
        return 0.0
    if v1 == 0 and v2 == 0:
        return float("inf")
    return d / ((v1 / n1) + (v2 / n2)) ** 0.5


def detect(
    values,
    higher_is_worse: bool = True,
    min_back_window: int = 12,
    max_back_window: int = 24,
    fore_window: int = 12,
    t_threshold: float = 7,
    alert_threshold: float = 2.0,
    two_sided: bool = False,
    series_id: str = "",
) -> list[Alert]:
    x = np.asarray(values, dtype=float)
    n = len(x)
    t_vals = np.zeros(n)
    prev_cnt = np.zeros(n, dtype=int)
    next_cnt = np.zeros(n, dtype=int)
    hist_avg = np.zeros(n)
    fore_avg = np.zeros(n)
    last_seen = 0
    for i in range(1, n):
        lim = min(max(last_seen, min_back_window), max_back_window)
        j0 = max(0, i - lim)
        back = x[j0:i][::-1]  # nearest first, as in the original loop
        back = back[:max_back_window]
        fore = x[i : i + fore_window]
        prev_cnt[i] = len(back)
        next_cnt[i] = len(fore)
        hist_avg[i] = _weighted_stats(back, False)[0]
        fore_avg[i] = _weighted_stats(fore, False)[0]
        t_vals[i] = abs(_calc_t(back, fore))
        last_seen = 0 if t_vals[i] > t_threshold else last_seen + 1

    alerts: list[Alert] = []
    for i in range(1, n):
        if prev_cnt[i] < min_back_window or next_cnt[i] < fore_window:
            continue
        if t_vals[i] <= t_threshold:
            continue
        if t_vals[i - 1] > t_vals[i]:
            continue
        if i + 1 < n and t_vals[i + 1] > t_vals[i]:
            continue
        prev_v, new_v = hist_avg[i], fore_avg[i]
        pct = 100.0 * abs(new_v - prev_v) / prev_v if prev_v != 0 else 0.0
        if pct < alert_threshold:
            continue
        rel = (new_v - prev_v) / abs(prev_v) if prev_v != 0 else 0.0
        effect = rel if higher_is_worse else -rel
        if effect <= 0 and not two_sided:
            continue
        alerts.append(
            Alert(
                series_id=series_id,
                tau=i,
                t_alarm=min(i + fore_window - 1, n - 1),
                effect=float(effect),
                p_value=float("nan"),
                method="perfherder",
            )
        )
    return alerts
