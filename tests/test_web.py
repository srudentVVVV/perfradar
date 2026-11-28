from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from perfradar.web.app import create_app

EX = Path(__file__).resolve().parents[1] / "examples"


@pytest.fixture
def client(tmp_path):
    return TestClient(create_app(str(tmp_path / "web.db")))


def test_pages_render(client):
    for url in ["/", "/analyze", "/runs", "/series", "/experiments", "/docs"]:
        r = client.get(url)
        assert r.status_code == 200, url
    home = client.get("/").text
    assert "PerfRadar" in home and 'id="method"' in home and "R(c) = w₁·T" in home
    assert "theme-toggle" not in home and 'href="/docs"' not in home
    r = client.get("/about", follow_redirects=False)
    assert r.status_code == 301 and r.headers["location"] == "/#method"


def test_analyze_upload_flow(client):
    files = {
        "measurements": ("measurements.csv", (EX / "measurements.csv").read_bytes(), "text/csv"),
        "commits": ("commits.json", (EX / "commits.json").read_bytes(), "application/json"),
    }
    r = client.post("/analyze", files=files, data={"h0": "4"}, follow_redirects=False)
    assert r.status_code == 303
    url = r.headers["location"]
    page = client.get(url)
    assert page.status_code == 200 and "parse_json" in page.text and "data-chart" in page.text
    run_id = url.rsplit("/", 1)[1]
    assert client.get(f"/runs/{run_id}/report.html").status_code == 200
    assert client.get(f"/runs/{run_id}/result.json").json()["n_alerts"] == 1
    assert run_id in client.get("/runs").text


def test_analyze_example_button_and_demo(client):
    r = client.post("/analyze", data={"use_example": "1"}, follow_redirects=False)
    assert r.status_code == 303
    d1 = client.get("/demo", follow_redirects=False).headers["location"]
    d2 = client.get("/demo", follow_redirects=False).headers["location"]
    assert d1 == d2


def test_analyze_validation_error(client):
    files = {"measurements": ("m.csv", b"series,foo\na,1\n", "text/csv")}
    r = client.post("/analyze", files=files)
    assert r.status_code == 422 and "Колонка `value` відсутня" in r.text
    r = client.post("/analyze", data={})
    assert r.status_code == 422


def test_api(client):
    files = {"measurements": ("m.csv", (EX / "measurements.csv").read_bytes(), "text/csv")}
    r = client.post("/api/analyze", files=files, data={"params": '{"detector": {"h0": 4}}'})
    assert r.status_code == 200, r.text
    run_id = r.json()["run_id"]
    assert client.get("/api/runs").json()[0]["id"] == run_id
    j = client.get(f"/api/runs/{run_id}").json()
    assert j["n_series"] == 3
    assert "<html" in client.get(f"/api/runs/{run_id}/report").text
    series = client.get("/api/series").json()
    assert len(series) == 3
    sid = series[0]["id"]
    assert len(client.get(f"/api/series/{sid}").json()["points"]) == 80
    assert client.get("/api/runs/nope").status_code == 404
    assert client.get("/api/experiments/status").json()["status"] == "idle"
    bad = client.post("/api/analyze", files={"measurements": ("m.csv", b"x\n1\n", "text/csv")})
    assert bad.status_code == 422


def test_series_pages(tmp_path):
    from perfradar import service
    from perfradar.storage import db

    path = str(tmp_path / "s.db")
    service.ingest_synthetic(3, 1, conn=db.connect(path))
    c = TestClient(create_app(path))
    assert "syn-1-0000" in c.get("/series?q=syn").text
    assert c.get("/series?q=syn", headers={"HX-Request": "true"}).text.count("<tr>") == 3
    assert c.get("/series/syn-1-0000").status_code == 200
    r = c.get("/series/syn-1-0000/detect")
    assert r.status_code == 200 and "Робастний CUSUM" in r.text
    assert c.get("/series/nope").status_code == 404


def test_static_mode(tmp_path):
    from perfradar.web.app import series_slug

    c = TestClient(create_app(str(tmp_path / "static.db"), static=True))
    analyze = c.get("/analyze").text
    assert 'id="analyze-form"' not in analyze and "локальній версії" in analyze
    exp = c.get("/experiments").text
    assert 'hx-post="/experiments/' not in exp
    assert "hx-get" not in c.get("/series").text
    assert len(series_slug("mongo:sys-perf/a/{}")) == 12
