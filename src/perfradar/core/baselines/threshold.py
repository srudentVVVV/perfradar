"""Naive threshold rule (plan §5.1): new value vs median of the last W values, alert on > 5 %."""

from __future__ import annotations

from collections import deque

import numpy as np

from perfradar.models import Alert


def detect(
    values,
    higher_is_worse: bool = True,
    window: int = 20,
    rel_threshold: float = 0.05,
    min_history: int = 10,
    series_id: str = "",
) -> list[Alert]:
    """After an alert the window restarts from the alarm point (new level)."""
    sign = 1.0 if higher_is_worse else -1.0
    base: deque[float] = deque(maxlen=window)
    alerts: list[Alert] = []
    for t, v in enumerate(values):
        v = float(v)
        if len(base) >= min_history:
            m = float(np.median(base))
            rel = sign * (v - m) / max(abs(m), 1e-12)
            if rel > rel_threshold:
                alerts.append(Alert(series_id, t, t, rel, float("nan"), "threshold"))
                base.clear()
        base.append(v)
    return alerts
