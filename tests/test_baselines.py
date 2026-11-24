import numpy as np
import pytest

from perfradar.core.baselines import edivisive, pelt, perfherder
from perfradar.core.baselines.offline import online_by_prefix


def _step(n=200, cp=100, shift=0.2, seed=0):
    rng = np.random.default_rng(seed)
    x = 100 * (1 + 0.01 * rng.standard_normal(n))
    x[cp:] *= 1 + shift
    return x


def test_perfherder_detects_step_with_fore_window_delay():
    a = perfherder.detect(_step(), fore_window=12)
    assert len(a) == 1 and a[0].tau == 100 and a[0].t_alarm == 111
    assert perfherder.detect(_step(shift=-0.2)) == []
    assert len(perfherder.detect(_step(shift=-0.2), two_sided=True)) == 1


def test_pelt_offline_and_online():
    x = _step()
    assert pelt.segment(x) == [100]
    off = pelt.detect(x, online=False)
    assert [a.tau for a in off] == [100] and off[0].t_alarm == 100
    on = pelt.detect(x, online=True, step=5)
    assert on and on[0].tau == 100 and 100 < on[0].t_alarm <= 115
    rbf = pelt.segment(x, model="rbf", pen_factor=8)
    assert any(abs(c - 100) <= 2 for c in rbf)


def test_online_by_prefix_reports_each_cp_once():
    calls = []

    def seg(v):
        calls.append(len(v))
        return [50] if len(v) > 60 else []

    a = online_by_prefix(np.ones(100), seg, True, True, "x", step=10, min_len=20)
    assert [x.tau for x in a] == [50] and a[0].t_alarm == 60
    assert calls[-1] == 100


@pytest.mark.skipif(not edivisive.available(), reason="signal-processing-algorithms not installed")
def test_edivisive():
    a = edivisive.detect(_step(), pvalue=0.01, permutations=50)
    assert any(abs(x.tau - 100) <= 2 for x in a)
