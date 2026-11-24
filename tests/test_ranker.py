from datetime import UTC, datetime, timedelta

import pytest

from perfradar.core import rank_baselines
from perfradar.core.features import FeatureExtractor, FileHistory, RankingContext, added_lines
from perfradar.core.ranker import RiskRanker
from perfradar.models import Commit

T0 = datetime(2026, 1, 1, tzinfo=UTC)


def _c(h, minutes, files, added=5, text="", pos=10):
    return (
        Commit(
            hash=h,
            timestamp=T0 + timedelta(minutes=minutes),
            files=files,
            lines_added=added,
            lines_deleted=1,
            added_lines_text=text,
        ),
        pos,
    )


def _ctx(items, tau=10, prefixes=None, history=None, as_of=None):
    return RankingContext(
        tau=tau,
        candidates=[c for c, _ in items],
        positions={c.hash: p for c, p in items},
        component_prefixes=prefixes,
        history=history,
        as_of=as_of,
    )


def test_toy_culprit_ranked_first():
    items = [
        _c("docs", 1, ["README.md"], added=200, text="Some docs", pos=10),
        _c("culprit", 2, ["src/parser/json.py"], added=12, text="for x in a:\n    b.append(x)"),
        _c("ui", 3, ["src/ui/button.py"], added=3, text="color = 'red'", pos=10),
        _c("old", 0, ["src/parser/util.py"], added=2, text="x = 1", pos=8),
    ]
    ranked = RiskRanker().rank(_ctx(items, prefixes=["src/parser/"]))
    assert ranked[0].commit.hash == "culprit"
    assert ranked[0].rank == 1
    assert set(ranked[0].components) == {"T", "F", "H", "D"}
    assert all(0 <= v <= 1 for r in ranked for v in r.components.values())


def test_neutral_f_without_mapping():
    ((c, p),) = [_c("a", 0, ["x.py"])]
    f = FeatureExtractor().extract(c, _ctx([(c, p)]))
    assert f["F"] == 0.5
    assert f["T"] == pytest.approx(1.0)


def test_history_has_no_future_leakage():
    h = FileHistory()
    past = Commit("p", T0 - timedelta(days=2), files=["a.py"])
    future = Commit("f", T0 + timedelta(days=2), files=["a.py"])
    h.add_commits([past, future])
    h.add_culprit(past, known_at=T0 - timedelta(days=1))
    h.add_culprit(future, known_at=T0 + timedelta(days=3))
    assert h.chg("a.py", T0) == 1 and h.reg("a.py", T0) == 1
    c = Commit("c", T0, files=["a.py"])
    ctx = _ctx([(c, 10)], history=h, as_of=T0)
    assert FeatureExtractor().historical(c, ctx) == pytest.approx((1 + 1) / (1 + 2))
    # after the future culprit is known, H changes - proves only `as_of` limits it
    ctx2 = _ctx([(c, 10)], history=h, as_of=T0 + timedelta(days=4))
    assert FeatureExtractor().historical(c, ctx2) == pytest.approx((2 + 1) / (2 + 2))


def test_fit_weights_nonnegative_normalised():
    samples = []
    for k in range(20):
        items = [
            _c(f"cul{k}", 2, ["src/parser/a.py"], text="for x in y: append(x)", pos=10),
            _c(f"n1{k}", 1, ["docs/a.md"], pos=7),
            _c(f"n2{k}", 0, ["src/ui/b.py"], pos=6),
        ]
        samples.append((_ctx(items, prefixes=["src/parser/"]), {f"cul{k}"}))
    r = RiskRanker()
    w = r.fit(samples)
    assert all(v >= 0 for v in w.values())
    assert sum(w.values()) == pytest.approx(1.0)
    w2 = RiskRanker().fit(samples, drop=["T"])
    assert w2["T"] == 0


def test_rank_baselines():
    items = [_c("a", 0, ["x"], added=1000, pos=8), _c("b", 5, ["y"], added=1, pos=10)]
    ctx = _ctx(items)
    assert rank_baselines.last_commit(ctx) == ["b", "a"]
    assert rank_baselines.only_t(ctx) == ["b", "a"]
    assert rank_baselines.only_size(ctx) == ["a", "b"]
    t1, t3, t5, rr = rank_baselines.random_rank_stats(4, 1, perms=1000)
    assert t1 == pytest.approx(0.25, abs=0.05) and t5 == 1.0


def test_added_lines_parser():
    diff = "--- a/x\n+++ b/x\n@@\n-old\n+new1\n+new2\n context"
    assert added_lines(diff) == (2, 1, "new1\nnew2")
