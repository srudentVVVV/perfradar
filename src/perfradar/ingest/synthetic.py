"""Synthetic benchmark series with known regressions (plan §6.1).

Lives inside the package (not only in experiments/) so that ``perfradar ingest synthetic``
and the web UI can use it; ``experiments/synthetic.py`` is a thin script around it.
"""

from __future__ import annotations

from dataclasses import dataclass, field

import numpy as np

NOISE_LEVELS = (0.01, 0.03, 0.05)
SHIFT_SIZES = (0.01, 0.03, 0.05, 0.10)


@dataclass
class SyntheticSeries:
    id: str
    values: np.ndarray
    change_points: list[int]
    shifts: list[float]
    noise: float
    params: dict = field(default_factory=dict)


def make_series(
    rng: np.random.Generator,
    n: int = 300,
    mu: float = 100.0,
    noise: float = 0.03,
    change_points: list[int] | None = None,
    shifts: list[float] | None = None,
    outlier_rate: float = 0.02,
    outlier_range: tuple[float, float] = (1.5, 3.0),
    bimodal: float = 0.0,
    bimodal_gap: float = 0.05,
) -> np.ndarray:
    """Level-shift series: each shift multiplies the current level by (1 + shift)."""
    level = np.full(n, mu, dtype=float)
    for cp, sh in zip(change_points or [], shifts or [], strict=True):
        level[cp:] *= 1.0 + sh
    x = level * (1.0 + noise * rng.standard_normal(n))
    if bimodal > 0:
        mask = rng.random(n) < bimodal
        x[mask] *= 1.0 + bimodal_gap
    if outlier_rate > 0:
        mask = rng.random(n) < outlier_rate
        x[mask] *= rng.uniform(*outlier_range, size=int(mask.sum()))
    return x


def generate(
    n_series: int = 200,
    seed: int = 42,
    length: tuple[int, int] = (200, 500),
    noise_levels: tuple[float, ...] = NOISE_LEVELS,
    shift_sizes: tuple[float, ...] = SHIFT_SIZES,
    max_shifts: int = 3,
    p_no_shift: float = 0.25,
    min_gap: int = 40,
    margin_start: int = 40,
    bimodal_rate: float = 0.2,
) -> list[SyntheticSeries]:
    """Deterministic for a given seed. ~p_no_shift of series have no change (for FP rate)."""
    rng = np.random.default_rng(seed)
    out: list[SyntheticSeries] = []
    for i in range(n_series):
        n = int(rng.integers(length[0], length[1] + 1))
        noise = float(rng.choice(noise_levels))
        k = 0 if rng.random() < p_no_shift else int(rng.integers(1, max_shifts + 1))
        cps: list[int] = []
        attempts = 0
        while len(cps) < k and attempts < 1000:
            attempts += 1
            c = int(rng.integers(margin_start, n - 20))
            if all(abs(c - o) >= min_gap for o in cps):
                cps.append(c)
        cps.sort()
        shifts = [float(rng.choice(shift_sizes)) for _ in cps]
        bimodal = 0.15 if rng.random() < bimodal_rate else 0.0
        x = make_series(rng, n=n, noise=noise, change_points=cps, shifts=shifts, bimodal=bimodal)
        out.append(
            SyntheticSeries(
                id=f"syn-{seed}-{i:04d}",
                values=x,
                change_points=cps,
                shifts=shifts,
                noise=noise,
                params={"n": n, "noise": noise, "bimodal": bimodal, "seed": seed},
            )
        )
    return out


def sensitivity_grid(
    seed: int = 42,
    reps: int = 50,
    n: int = 300,
    noise_levels: tuple[float, ...] = NOISE_LEVELS,
    shift_sizes: tuple[float, ...] = (0.01, 0.02, 0.03, 0.05, 0.075, 0.10),
    cp: int = 150,
) -> list[SyntheticSeries]:
    """One shift at a fixed point, every (noise, shift) pair repeated ``reps`` times (E2)."""
    rng = np.random.default_rng(seed)
    out = []
    for noise in noise_levels:
        for sh in shift_sizes:
            for r in range(reps):
                x = make_series(rng, n=n, noise=noise, change_points=[cp], shifts=[sh])
                out.append(
                    SyntheticSeries(
                        id=f"grid-{noise:.2f}-{sh:.3f}-{r}",
                        values=x,
                        change_points=[cp],
                        shifts=[sh],
                        noise=noise,
                        params={"noise": noise, "shift": sh, "rep": r},
                    )
                )
    return out
