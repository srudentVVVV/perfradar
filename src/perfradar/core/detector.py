"""Robust CUSUM detector with noise-adaptive threshold and statistical confirmation (plan §4.1).

Implementation notes (interpretations of the plan, documented as deviations):

* Batch ``detect`` is implemented by feeding ``update`` point by point, so both modes are
  identical by construction.
* Warm-up: analysis starts once the baseline window holds ``min_history`` points; the window
  then keeps growing up to ``window`` points and slides afterwards.
* Delayed decision: when ``S > h_t`` at index ``t`` the candidate ``tau = last_zero + 1`` is
  confirmed at ``t_a = max(t, tau + n_confirm - 1)``. In streaming mode ``update`` returns
  ``None`` until ``t_a`` arrives.
* Rejected candidate: CUSUM is reset and points ``t+1..t_a`` (already received) are re-processed
  normally, exactly as the sequential pseudo-code in the plan would do.
* Baseline update: the plan adds x[t] to the baseline only when "S == 0 or z < k", which in
  practice admits only values below m + k*sigma and biases median/MAD downwards (many false
  alarms). Instead, points of an ongoing excursion (S > 0) are held back and released into the
  baseline once S returns to 0 without an alarm; they are discarded if a candidate is raised.
* Accepted candidate: the new baseline is ``x[tau..t_a]``; it is filled up with the following
  points (warm-up again) until it holds ``min_history`` points, then monitoring resumes.
"""

from __future__ import annotations

from collections import deque
from dataclasses import dataclass, field

import numpy as np
from scipy.stats import mannwhitneyu

from perfradar.config import DetectorConfig
from perfradar.models import Alert

MAD_SCALE = 1.4826


@dataclass
class DetectionTrace:
    """Per-index diagnostics for plotting. NaN where the detector was not monitoring."""

    s: list[float] = field(default_factory=list)  # CUSUM statistic (regression direction)
    h: list[float] = field(default_factory=list)  # adaptive threshold
    median: list[float] = field(default_factory=list)  # baseline median
    s_down: list[float] = field(default_factory=list)  # only when two_sided

    def _ensure(self, n: int) -> None:
        for arr in (self.s, self.h, self.median, self.s_down):
            while len(arr) < n:
                arr.append(float("nan"))

    def to_dict(self) -> dict[str, list[float | None]]:
        def clean(a: list[float]) -> list[float | None]:
            return [None if np.isnan(v) else round(float(v), 6) for v in a]

        return {"s": clean(self.s), "h": clean(self.h), "median": clean(self.median)}


@dataclass
class _Pending:
    t: int  # index where S crossed the threshold
    tau: int
    t_a: int
    direction: int  # +1 regression, -1 improvement (relative to "worse")


class RobustCusumDetector:
    """Online detector. Use ``update`` for streaming, ``detect`` for whole series."""

    def __init__(
        self,
        config: DetectorConfig | None = None,
        higher_is_worse: bool = True,
        series_id: str = "",
        **overrides: float,
    ) -> None:
        cfg = config or DetectorConfig()
        if overrides:
            cfg = cfg.model_copy(update=overrides)
        self.cfg = cfg
        self.higher_is_worse = higher_is_worse
        self.series_id = series_id
        self.sign = 1.0 if higher_is_worse else -1.0
        self.method = "robust_cusum" if cfg.adaptive else "cusum_fixed"
        if cfg.variant != "plan":
            self.method += f"_{cfg.variant}"
        self.reset()

    # ------------------------------------------------------------------ state

    def reset(self) -> None:
        self.x: list[float] = []
        self.base: deque[float] = deque(maxlen=self.cfg.window)
        self.next_t = 0
        self.pending: _Pending | None = None
        # one accumulator per direction: +1 = towards "worse", -1 = towards "better"
        self.S = {1: 0.0, -1: 0.0}
        self.last_zero = {1: -1, -1: -1}
        self.hold: list[float] = []  # points of an unresolved CUSUM excursion
        self.noise_floor = 0.0  # V5: pre-alert noise kept while the new base is short
        self.warm_target = self.cfg.min_history  # points needed before monitoring (V5)
        self.trace = DetectionTrace()
        self.alerts: list[Alert] = []

    # ------------------------------------------------------------------ helpers

    def _baseline_stats(self) -> tuple[float, float, float]:
        b = np.fromiter(self.base, dtype=float)
        m = float(np.median(b))
        if self.cfg.noise_est == "mad_diff" and len(b) > 2:
            # V4: scale from first differences — insensitive to slow drift / level mixtures
            d = np.diff(b)
            s = MAD_SCALE * float(np.median(np.abs(d - np.median(d)))) / np.sqrt(2.0)
        else:
            s = MAD_SCALE * float(np.median(np.abs(b - m)))
        s = max(s, 1e-3 * abs(m), 1e-12)
        noise = s / max(abs(m), 1e-12)
        if self.noise_floor > noise:
            # V5: until the new base is full, do not trust a smaller noise estimate
            if len(self.base) >= self.cfg.window:
                self.noise_floor = 0.0
            else:
                noise = self.noise_floor
                s = noise * max(abs(m), 1e-12)
        return m, s, noise

    def _n_confirm(self, noise: float) -> int:
        """V3: n_confirm * (1 + mult * noise), capped; equals n_confirm when mult = 0."""
        cfg = self.cfg
        if cfg.confirm_noise_mult <= 0:
            return cfg.n_confirm
        n = int(round(cfg.n_confirm * (1.0 + cfg.confirm_noise_mult * noise)))
        return max(cfg.n_confirm, min(n, max(cfg.n_confirm_max, cfg.n_confirm)))

    def _threshold(self, noise: float) -> float:
        if not self.cfg.adaptive:
            return self.cfg.h0
        return self.cfg.h0 * (1.0 + self.cfg.lam * noise)

    def _directions(self) -> tuple[int, ...]:
        return (1, -1) if self.cfg.two_sided else (1,)

    # ------------------------------------------------------------------ core loop

    def update(self, value: float) -> Alert | None:
        """Consume one new value; return an Alert if one is confirmed now."""
        self.x.append(float(value))
        before = len(self.alerts)
        self._advance()
        new = self.alerts[before:]
        return new[-1] if new else None

    def detect(
        self, values, return_trace: bool = False
    ) -> list[Alert] | tuple[list[Alert], DetectionTrace]:
        self.reset()
        for v in values:
            self.update(v)
        self.trace._ensure(len(self.x))
        if return_trace:
            return list(self.alerts), self.trace
        return list(self.alerts)

    def _advance(self) -> None:
        last = len(self.x) - 1
        while True:
            if self.pending is not None:
                if last < self.pending.t_a:
                    return
                self._decide()
                continue
            if self.next_t > last:
                return
            self._monitor(self.next_t)
            self.next_t += 1

    def _monitor(self, t: int) -> None:
        cfg = self.cfg
        xt = self.x[t]
        self.trace._ensure(t + 1)
        if len(self.base) < self.warm_target:
            self.base.append(xt)
            self.hold.clear()
            for d in (1, -1):
                self.S[d] = 0.0
                self.last_zero[d] = t
            return

        m, s, noise = self._baseline_stats()
        h_t = self._threshold(noise)
        z_raw = self.sign * (xt - m) / s
        crossed: int | None = None
        for d in self._directions():
            z = float(np.clip(d * z_raw, -cfg.z_clip, cfg.z_clip))
            self.S[d] = max(0.0, self.S[d] + z - cfg.k)
            if self.S[d] == 0.0:
                self.last_zero[d] = t
            if self.S[d] > h_t and crossed is None:
                crossed = d

        self.trace.s[t] = self.S[1]
        self.trace.s_down[t] = self.S[-1]
        self.trace.h[t] = h_t
        self.trace.median[t] = m

        if crossed is not None:
            tau = self.last_zero[crossed] + 1
            t_a = max(t, tau + self._n_confirm(noise) - 1)
            self.pending = _Pending(t=t, tau=tau, t_a=t_a, direction=crossed)
            self.hold.clear()
            return
        if all(self.S[d] == 0.0 for d in self._directions()):
            # excursion resolved without alarm: held points were ordinary noise
            self.base.extend(self.hold)
            self.base.append(xt)
            self.hold.clear()
        else:
            self.hold.append(xt)

    def _decide(self) -> None:
        cfg = self.cfg
        p = self.pending
        assert p is not None
        self.pending = None
        m, _s, noise = self._baseline_stats()
        after = np.asarray(self.x[p.tau : p.t_a + 1], dtype=float)
        before = np.fromiter(self.base, dtype=float)
        k = self.sign * p.direction  # orientation in which "after" should be larger
        try:
            pval = float(mannwhitneyu(k * after, k * before, alternative="greater").pvalue)
        except ValueError:
            pval = 1.0
        rel = (float(np.median(after)) - m) / max(abs(m), 1e-12)
        effect = self.sign * rel  # >0 = regression, <0 = improvement
        delta = max(cfg.delta_min, cfg.delta_noise_mult * noise)

        for d in (1, -1):
            self.S[d] = 0.0
            self.last_zero[d] = p.t

        if pval < cfg.alpha and p.direction * effect > delta:
            alert = Alert(
                series_id=self.series_id,
                tau=p.tau,
                t_alarm=p.t_a,
                effect=float(effect),
                p_value=pval,
                method=self.method,
            )
            self.alerts.append(alert)
            if cfg.noise_carry:
                self.noise_floor = max(self.noise_floor, noise)
            self.warm_target = min(cfg.window, max(cfg.min_history, cfg.rearm_min))
            self.base = deque(after.tolist()[-cfg.window :], maxlen=cfg.window)
            for d in (1, -1):
                self.last_zero[d] = p.t_a
            self.next_t = p.t_a + 1
        else:
            # rejected: re-process t+1..t_a with a fresh CUSUM
            self.next_t = p.t + 1


def detect(values, higher_is_worse: bool = True, config: DetectorConfig | None = None, **kw):
    """Convenience wrapper: batch detection on a list/array of values."""
    return RobustCusumDetector(config, higher_is_worse=higher_is_worse, **kw).detect(values)
