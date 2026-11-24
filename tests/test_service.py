import json
from pathlib import Path

import pytest
from typer.testing import CliRunner

from perfradar import service
from perfradar.cli import app
from perfradar.report.render import render_html, render_json

EX = Path(__file__).resolve().parents[1] / "examples"


def test_analyze_examples_ranks_culprit_first(conn):
    res = service.analyze_files(
        EX / "measurements.csv",
        commits=EX / "commits.json",
        components=EX / "components.yaml",
        conn=conn,
    )
    alerts = [(s.series.name, a) for s in res.series for a in s.alerts]
    assert [n for n, _ in alerts] == ["parse_json"]
    a = alerts[0][1]
    assert 50 <= a.alert.tau <= 54 and a.alert.effect > 0.08
    assert a.ranking[0].commit.message.startswith("parser: validate nested keys")
    # read back from DB gives the same alerts and ranking
    back = service.get_result(res.run_id, conn)
    b = [a for s in back.series for a in s.alerts][0]
    assert b.alert == a.alert
    assert [r.commit.hash for r in b.ranking] == [r.commit.hash for r in a.ranking]
    html = render_html(back)
    assert "parse_json" in html and "plotly" in html
    assert json.loads(render_json(back))["n_alerts"] == 1


def test_analyze_without_commits_and_filter(conn):
    res = service.analyze_files(EX / "measurements.csv", series_filter="sort_items", conn=conn)
    assert len(res.series) == 1 and not res.has_commits
    with pytest.raises(service.IngestError):
        service.analyze_files(EX / "measurements.csv", series_filter="nope", conn=conn)


def test_commit_positions_by_time_and_revision():
    from datetime import UTC, datetime, timedelta

    from perfradar.models import Commit

    t0 = datetime(2026, 1, 1, tzinfo=UTC)
    commits = [Commit(f"h{i}", t0 + timedelta(hours=i)) for i in range(4)]
    ts = [t0 + timedelta(hours=i, minutes=30) for i in range(0, 4, 2)]
    assert service.commit_positions(commits, [None, None], ts) == {"h0": 0, "h1": 1, "h2": 1}
    pos = service.commit_positions(commits, ["h1", "h3"], [None, None])
    assert pos == {"h0": 0, "h1": 0, "h2": 1, "h3": 1}


def test_synthetic_ingest(conn):
    assert service.ingest_synthetic(5, 1, conn=conn) == 5
    d = service.detect_series("syn-1-0000", conn=conn)
    assert "robust_cusum" in d["methods"] and "perfherder" in d["methods"]


def test_cli_analyze_fail_on_alert(tmp_path):
    out = tmp_path / "r.html"
    r = CliRunner().invoke(
        app,
        [
            "analyze",
            "--measurements",
            str(EX / "measurements.csv"),
            "--commits",
            str(EX / "commits.json"),
            "--report",
            str(out),
            "--fail-on-alert",
        ],
    )
    assert r.exit_code == 1, r.output
    assert out.exists() and "parse_json" in r.output
    run_id = r.output.split("Прогін ")[1].split(":")[0]
    r2 = CliRunner().invoke(app, ["report", run_id, "--out", str(tmp_path / "b.html")])
    assert r2.exit_code == 0, r2.output


def test_cli_bad_input(tmp_path):
    bad = tmp_path / "bad.csv"
    bad.write_text("series,foo\na,1\n")
    r = CliRunner().invoke(app, ["analyze", "--measurements", str(bad)])
    assert r.exit_code == 2 and "value" in r.output
