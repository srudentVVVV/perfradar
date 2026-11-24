import math

import pytest

from perfradar.core.baselines import threshold
from perfradar.core.metrics import (
    consensus_points,
    evaluate_detection,
    evaluate_ranking,
    match_alerts,
    tcpd_f1,
)


def test_match_alerts_basic():
    c = match_alerts(alarms=[52, 103, 300], truth=[50, 100, 200], margin=5, n_points=1000)
    assert (c.tp, c.fp, c.fn) == (2, 1, 1)
    assert c.delays == [2, 3]
    s = c.summary()
    assert s["precision"] == pytest.approx(2 / 3)
    assert s["recall"] == pytest.approx(2 / 3)
    assert s["fp_per_1000"] == pytest.approx(1.0)
    assert s["delay_median"] == 2.5


def test_alarm_before_change_is_fp_and_each_truth_matched_once():
    c = match_alerts(alarms=[48, 51, 52], truth=[50], margin=5)
    assert (c.tp, c.fp, c.fn) == (1, 2, 0)
    assert c.delays == [1]


def test_evaluate_detection_micro_macro():
    res = evaluate_detection([([10], [10], 100), ([], [], 100), ([5], [], 100)], margin=5)
    assert res["micro"]["tp"] == 1 and res["micro"]["fp"] == 1
    assert res["macro"]["f1"] == pytest.approx((1 + 1 + 0) / 3)


def test_consensus():
    ann = {"a": [100, 200], "b": [101, 300], "c": [99]}
    assert consensus_points(ann, tolerance=2) == [100]


def test_tcpd_f1_perfect_and_empty():
    assert tcpd_f1({"a": [50], "b": [52]}, [51], margin=5)["f1"] == pytest.approx(1.0)
    r = tcpd_f1({"a": [50]}, [], margin=5)
    assert r["precision"] == 1.0 and r["recall"] == 0.5


def test_ranking_metrics():
    s = evaluate_ranking([1, 3, None, 2], [10, 10, 10, 10])
    assert s.top1 == 0.25 and s.top3 == 0.75 and s.top5 == 0.75
    assert s.mrr == pytest.approx((1 + 1 / 3 + 0 + 0.5) / 4)
    assert s.mean_candidates == 10
    assert evaluate_ranking([], []).n == 0


def test_threshold_baseline():
    x = [100.0] * 30 + [110.0] * 30
    alerts = threshold.detect(x)
    assert len(alerts) == 1 and alerts[0].t_alarm == 30
    assert math.isnan(alerts[0].p_value)
