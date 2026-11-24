"""E-Divisive baseline (plan §5.1, §5.3).

Uses MongoDB's ``signal-processing-algorithms`` (same implementation REALISE-Performance runs in
``cpdbench_mongodb.py``). The package pins numpy<2 but works with numpy 2 at runtime, so it is an
optional dependency installed with ``pip install --no-deps signal-processing-algorithms``.

E-Divisive is O(n^2 * permutations) per run, so prefix-based online evaluation is infeasible
for ~2000-point series; it is evaluated offline (t_alarm = tau) and this is reported as such.
"""

from __future__ import annotations

import numpy as np

from perfradar.core.baselines.offline import offline_alerts
from perfradar.models import Alert

GRID = {"pvalue": [0.01, 0.05], "permutations": [100]}


def available() -> bool:
    try:
        from signal_processing_algorithms.energy_statistics import (  # noqa: F401
            energy_statistics,
        )
    except Exception:
        return False
    return True


def segment(x: np.ndarray, pvalue: float = 0.01, permutations: int = 100, seed: int = 42):
    from signal_processing_algorithms.energy_statistics import energy_statistics

    np.random.seed(seed)  # the library uses the global numpy RNG for permutations
    return sorted(
        int(c)
        for c in energy_statistics.e_divisive(
            [float(v) for v in x], pvalue=pvalue, permutations=permutations
        )
    )


def detect(
    values,
    higher_is_worse: bool = True,
    two_sided: bool = False,
    series_id: str = "",
    **params,
) -> list[Alert]:
    x = np.asarray(values, dtype=float)
    return offline_alerts(
        x, segment(x, **params), higher_is_worse, two_sided, "edivisive_offline", series_id
    )
