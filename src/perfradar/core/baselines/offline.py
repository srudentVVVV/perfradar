"""Helpers for offline change-point methods (PELT, E-Divisive)."""

from __future__ import annotations

from collections.abc import Callable

import numpy as np

from perfradar.models import Alert

Segmenter = Callable[[np.ndarray], list[int]]


def _effect(x: np.ndarray, cp: int, higher_is_worse: bool, w: int = 20) -> float:
    before = x[max(0, cp - w) : cp]
    after = x[cp : cp + w]
    if len(before) == 0 or len(after) == 0:
        return 0.0
    m = float(np.median(before))
    rel = (float(np.median(after)) - m) / max(abs(m), 1e-12)
    return rel if higher_is_worse else -rel


def offline_alerts(
    x: np.ndarray,
    cps: list[int],
    higher_is_worse: bool,
    two_sided: bool,
    method: str,
    series_id: str = "",
) -> list[Alert]:
    """Offline: the whole series is known, t_alarm = tau (no detection delay)."""
    out = []
    for cp in cps:
        eff = _effect(x, cp, higher_is_worse)
        if eff > 0 or two_sided:
            out.append(Alert(series_id, cp, cp, eff, float("nan"), method))
    return out


def online_by_prefix(
    x: np.ndarray,
    segment: Segmenter,
    higher_is_worse: bool,
    two_sided: bool,
    method: str,
    step: int = 5,
    min_len: int = 20,
    tol: int = 5,
    series_id: str = "",
) -> list[Alert]:
    """Plan §5.1: run the offline method on prefixes x[0..t] every ``step`` points; a change
    point that appears for the first time (not within ``tol`` of an already reported one)
    becomes an alert with t_alarm = t."""
    reported: list[int] = []
    out: list[Alert] = []
    n = len(x)
    ends = list(range(min_len, n, step))
    if not ends or ends[-1] != n - 1:
        ends.append(n - 1)
    for t in ends:
        prefix = x[: t + 1]
        for cp in segment(prefix):
            if cp <= 0 or cp > t:
                continue
            if any(abs(cp - r) <= tol for r in reported):
                continue
            eff = _effect(prefix, cp, higher_is_worse)
            # only an emitted alert blocks nearby points: a transient boundary point with no
            # effect yet must not hide the real change found on a longer prefix
            if eff > 0 or two_sided:
                reported.append(cp)
                out.append(Alert(series_id, cp, t, eff, float("nan"), method))
    return out
