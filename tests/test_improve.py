from perfradar.core.metrics import DetectionCounts
from perfradar.exp import improve


def test_vote_requires_both_methods_close():
    cus = [(10, 13), (50, 53), (90, 95)]
    ph = [(11, 15), (91, 100)]
    assert improve.vote(cus, ph, tol=2) == [(10, 15)]
    assert improve.vote(cus, ph, tol=5) == [(10, 15), (90, 100)]


def test_sample_configs_common_random_numbers():
    a = improve.sample_configs("V1", 20)
    b = improve.sample_configs("V4", 20)
    assert [x["h0"] for x in a] == [x["h0"] for x in b]
    assert all(x["noise_est"] == "mad_diff" and x["variant"] == "V4" for x in b)
    assert all(x["min_history"] <= x["window"] for x in a)


def test_cross_validation_selects_on_one_fold_scores_on_other():
    good = [DetectionCounts(tp=1, fp=0, fn=0, n_points=100) for _ in range(8)]
    bad = [DetectionCounts(tp=0, fp=1, fn=1, n_points=100) for _ in range(8)]
    cv = improve.cross_validate([bad, good], 8)
    assert cv["f1"] == 1.0 and all(f["config_index"] == 1 for f in cv["folds"])


def test_paired_diff_and_bootstrap():
    a = [DetectionCounts(tp=1, fp=0, fn=0, n_points=10) for _ in range(20)]
    b = [DetectionCounts(tp=0, fp=1, fn=1, n_points=10) for _ in range(20)]
    d = improve.paired_diff(a, b, n_boot=200)
    assert d["diff"] == 1.0 and d["lo"] > 0
    ci = improve.bootstrap(a, b=100)
    assert ci["f1_lo"] == ci["f1_hi"] == 1.0
