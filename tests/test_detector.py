"""Detector acceptance tests from plan §11."""

import numpy as np
import pytest

from perfradar.config import DetectorConfig
from perfradar.core.detector import RobustCusumDetector, detect
from perfradar.ingest.synthetic import make_series


def _noise(rng, n=300, noise=0.03, **kw):
    return make_series(rng, n=n, noise=noise, outlier_rate=0.0, **kw)


def test_stationary_false_alarm_rate():
    rng = np.random.default_rng(1)
    hits = sum(bool(detect(_noise(rng, noise=0.03))) for _ in range(200))
    assert hits / 200 <= 0.05


def test_shift_detected_quickly():
    rng = np.random.default_rng(2)
    ok = 0
    for _ in range(100):
        x = _noise(rng, noise=0.02, change_points=[150], shifts=[0.10])
        alerts = detect(x)
        if any(150 <= a.t_alarm <= 155 and abs(a.tau - 150) <= 3 for a in alerts):
            ok += 1
    assert ok >= 95


def test_single_outlier_ignored():
    rng = np.random.default_rng(3)
    x = _noise(rng, noise=0.02)
    x[120] *= 3.0
    assert detect(x) == []


def test_batch_equals_streaming():
    rng = np.random.default_rng(4)
    for _ in range(20):  # includes rejected candidates caused by outliers
        x = make_series(
            rng, n=400, noise=0.02, change_points=[100, 250], shifts=[0.10, 0.10], outlier_rate=0.03
        )
        batch = detect(x)
        d = RobustCusumDetector()
        stream = [a for v in x if (a := d.update(v)) is not None]
        assert batch == stream
    assert len(batch) >= 2


def test_throughput_drop_lower_is_worse():
    rng = np.random.default_rng(5)
    x = _noise(rng, noise=0.02, change_points=[150], shifts=[-0.10])
    assert detect(x, higher_is_worse=True) == []
    alerts = detect(x, higher_is_worse=False)
    assert len(alerts) == 1 and alerts[0].effect == pytest.approx(0.10, abs=0.03)


def test_improvements_only_when_two_sided():
    rng = np.random.default_rng(6)
    x = _noise(rng, noise=0.02, change_points=[150], shifts=[-0.10])
    alerts = detect(x, two_sided=True)
    assert len(alerts) == 1 and alerts[0].effect < 0


def test_trace_and_determinism():
    rng = np.random.default_rng(7)
    x = _noise(rng, noise=0.02, change_points=[150], shifts=[0.10])
    a1, tr = RobustCusumDetector().detect(x, return_trace=True)
    a2 = detect(x)
    assert a1 == a2
    assert len(tr.s) == len(x) == len(tr.h)
    assert np.isnan(tr.s[0]) and not np.isnan(tr.s[50])


def test_fixed_threshold_mode():
    rng = np.random.default_rng(8)
    x = _noise(rng, noise=0.02, change_points=[150], shifts=[0.10])
    alerts = detect(x, config=DetectorConfig(adaptive=False))
    assert alerts and alerts[0].method == "cusum_fixed"


def test_short_series_no_crash():
    assert detect([1.0, 2.0, 3.0]) == []
    assert detect([]) == []
    assert detect([5.0] * 100) == []


IMPROVED = dict(noise_est="mad_diff", rearm_min=30, noise_carry=True, confirm_noise_mult=20.0)


def test_improved_options_keep_batch_equals_streaming():
    rng = np.random.default_rng(11)
    cfg = DetectorConfig(variant="improved", two_sided=True, **IMPROVED)
    for _ in range(10):
        x = make_series(
            rng,
            n=400,
            noise=0.03,
            change_points=[120, 260],
            shifts=[0.15, -0.15],
            outlier_rate=0.03,
        )
        batch = RobustCusumDetector(cfg).detect(x)
        d = RobustCusumDetector(cfg)
        assert batch == [a for v in x if (a := d.update(v)) is not None]
    assert batch and batch[0].method == "robust_cusum_improved"


def test_mad_diff_ignores_level_mixture():
    # bimodal baseline (two alternating levels in blocks): MAD of levels is large,
    # MAD of differences is not
    base = np.r_[np.full(20, 100.0), np.full(20, 110.0)] + np.random.default_rng(0).normal(
        0, 0.5, 40
    )
    d1 = RobustCusumDetector(DetectorConfig(window=40, min_history=20))
    d2 = RobustCusumDetector(DetectorConfig(window=40, min_history=20, noise_est="mad_diff"))
    for d in (d1, d2):
        d.base.extend(base)
    assert d2._baseline_stats()[2] < d1._baseline_stats()[2] / 3


def test_noise_adaptive_confirmation_and_rearm():
    d = RobustCusumDetector(DetectorConfig(n_confirm=4, confirm_noise_mult=20.0, n_confirm_max=9))
    assert d._n_confirm(0.0) == 4 and d._n_confirm(0.05) == 8 and d._n_confirm(0.5) == 9
    rng = np.random.default_rng(12)
    x = make_series(rng, n=300, noise=0.02, change_points=[100], shifts=[0.2], outlier_rate=0)
    plain = detect(x)
    rearm = detect(x, config=DetectorConfig(rearm_min=40))
    assert [a.tau for a in plain][:1] == [a.tau for a in rearm][:1] == [100]
