from datetime import UTC, datetime

from typer.testing import CliRunner

from perfradar.cli import app
from perfradar.config import load_config
from perfradar.models import Alert, Commit, Measurement, RankedCommit, Run, Series
from perfradar.storage import repo


def test_series_roundtrip(conn):
    repo.upsert_series(conn, Series(id="s1", name="parse", higher_is_worse=False, meta={"a": 1}))
    repo.replace_measurements(
        conn, "s1", [Measurement("s1", i, f"r{i}", None, float(i)) for i in range(5)]
    )
    s = repo.get_series(conn, "s1")
    assert s.higher_is_worse is False and s.meta == {"a": 1}
    ms = repo.get_measurements(conn, "s1")
    assert [m.value for m in ms] == [0, 1, 2, 3, 4]
    assert repo.list_series(conn)[0]["n"] == 5


def test_run_alert_rankings(conn):
    c = Commit(hash="abc", timestamp=datetime(2026, 1, 1, tzinfo=UTC), files=["a.py"])
    repo.upsert_commits(conn, [c])
    repo.create_run(conn, Run("run1", datetime.now(UTC), "analyze", {"x": 1}))
    aid = repo.insert_alert(conn, "run1", Alert("s1", 10, 13, 0.05, 0.01))
    repo.insert_rankings(conn, aid, [RankedCommit(c, 0.7, {"T": 1, "F": 0.5, "H": 0, "D": 0}, 1)])
    r = repo.get_rankings(conn, aid)
    assert r[0]["commit_hash"] == "abc" and r[0]["files"] == ["a.py"]
    assert repo.get_run(conn, "run1")["params"] == {"x": 1}
    assert repo.get_commits(conn, ["abc"])["abc"].timestamp.year == 2026


def test_config_defaults():
    cfg = load_config(overrides={"detector": {"window": 30}})
    assert cfg.detector.window == 30 and cfg.detector.k == 0.5
    assert abs(sum(cfg.ranker.weights.values()) - 1) < 1e-9


def test_cli_init_db(tmp_path):
    res = CliRunner().invoke(app, ["--db", str(tmp_path / "x.db"), "init-db"])
    assert res.exit_code == 0, res.output
    assert (tmp_path / "x.db").exists()
