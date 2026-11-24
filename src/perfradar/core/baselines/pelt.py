"""PELT baseline (plan §5.1). Penalty is tuned on the training split.

``ruptures`` is pure Python and needs 1-2 s per 2000-point series, which makes the prefix-based
online evaluation (hundreds of runs per series) infeasible. For the L2 cost we therefore use an
equivalent vectorised PELT (``pelt_l2``, tested against ``ruptures`` for identical output);
other cost models still go through ``ruptures``.

Penalty is expressed as ``pen_factor * sigma^2 * log(n)`` (BIC-like) where sigma is a robust
noise scale of the series, so a single factor transfers between series of different scale.
"""

from __future__ import annotations

import numpy as np
import ruptures as rpt

from perfradar.core.baselines.offline import offline_alerts, online_by_prefix
from perfradar.models import Alert

GRID = {"model": ["l2"], "pen_factor": [1, 2, 4, 8, 16, 32, 64]}


def _robust_sigma(x: np.ndarray) -> float:
    d = np.diff(x)
    if len(d) == 0:
        return 1.0
    mad = np.median(np.abs(d - np.median(d)))
    return max(1.4826 * mad / np.sqrt(2), 1e-9)


def pelt_l2(x: np.ndarray, pen: float, min_size: int = 5) -> list[int]:
    """Exact PELT with L2 cost: C(s, t) = sum x^2 - (sum x)^2 / (t - s) over x[s:t]."""
    x = np.asarray(x, dtype=float)
    n = len(x)
    c1 = np.concatenate([[0.0], np.cumsum(x)])
    c2 = np.concatenate([[0.0], np.cumsum(x * x)])
    f = np.full(n + 1, np.inf)
    f[0] = -pen
    last = np.zeros(n + 1, dtype=int)
    cands = np.array([0], dtype=int)
    for t in range(min_size, n + 1):
        ok = cands[t - cands >= min_size]
        if len(ok):
            seg = c2[t] - c2[ok] - (c1[t] - c1[ok]) ** 2 / (t - ok)
            tot = f[ok] + seg + pen
            j = int(np.argmin(tot))
            f[t] = tot[j]
            last[t] = ok[j]
            keep = ok[f[ok] + seg <= f[t]]
        else:
            keep = ok
        young = cands[t - cands < min_size]
        new = [t] if t <= n - min_size and t >= min_size else []
        cands = np.concatenate([keep, young, np.array(new, dtype=int)])
    bkps = []
    t = n
    while t > 0:
        s = int(last[t])
        if s > 0:
            bkps.append(s)
        t = s
    return sorted(bkps)


def segment(
    x: np.ndarray, model: str = "l2", pen_factor: float = 8.0, min_size: int = 5, jump: int = 1
) -> list[int]:
    x = np.asarray(x, dtype=float)
    n = len(x)
    if n < 2 * min_size:
        return []
    if model == "l2":
        sig = _robust_sigma(x)
        pen = pen_factor * sig**2 * np.log(n)
        if jump == 1:
            return pelt_l2(x, pen, min_size)
    else:  # rbf works on a normalized scale
        x = (x - np.median(x)) / _robust_sigma(x)
        pen = pen_factor * np.log(n)
    algo = rpt.Pelt(model=model, min_size=min_size, jump=jump).fit(x.reshape(-1, 1))
    bkps = algo.predict(pen=pen)
    return [b for b in bkps if b < n]


def detect(
    values,
    higher_is_worse: bool = True,
    two_sided: bool = False,
    online: bool = True,
    step: int = 5,
    series_id: str = "",
    **params,
) -> list[Alert]:
    x = np.asarray(values, dtype=float)
    seg = lambda v: segment(v, **params)  # noqa: E731
    if online:
        return online_by_prefix(
            x, seg, higher_is_worse, two_sided, "pelt", step=step, series_id=series_id
        )
    return offline_alerts(x, seg(x), higher_is_worse, two_sided, "pelt_offline", series_id)
