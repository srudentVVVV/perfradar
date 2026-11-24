import json

import httpx
import pytest

from perfradar.ingest import csv_json
from perfradar.ingest.bugzilla import Bugzilla
from perfradar.ingest.csv_json import IngestError
from perfradar.ingest.http import CachedClient
from perfradar.ingest.treeherder import Treeherder, bug_ids, parse_raw_rev


def test_csv_ok_and_sorted_by_timestamp():
    csv = (
        "series,revision,timestamp,value\n"
        "a,r2,2026-01-02T00:00:00Z,2\n"
        "a,r1,2026-01-01T00:00:00Z,1\n"
        "b,r1,,5\n"
    )
    s = csv_json.load_measurements(csv.encode(), "m.csv", min_points=1)
    assert s["a"].values == [1, 2] and s["a"].revisions == ["r1", "r2"]
    assert s["b"].timestamps == [None]


@pytest.mark.parametrize(
    "text, msg",
    [
        ("series,revision,timestamp\na,r,2026-01-01\n", "Колонка `value` відсутня"),
        ("series,value\na,abc\n", "не є числом"),
        ("series,value\n,1\n", "порожня назва"),
        ("series,timestamp,value\na,yesterday,1\n", "Некоректна дата"),
        ("[1, 2", "Некоректний JSON"),
    ],
)
def test_csv_errors(text, msg):
    with pytest.raises(IngestError, match=msg):
        csv_json.load_measurements(text.encode(), "m.csv", min_points=1)


def test_too_short_series():
    text = "series,value\n" + "".join(f"a,{i}\n" for i in range(5))
    with pytest.raises(IngestError, match="коротший за 10 точок"):
        csv_json.load_measurements(text.encode(), "m.csv")


def test_json_and_pytest_benchmark():
    arr = [{"series": "x", "revision": "r", "value": 1.5}]
    assert csv_json.load_measurements(json.dumps(arr).encode(), "m.json", 1)["x"].values == [1.5]
    pb = [
        {
            "commit_info": {"id": f"c{i}", "time": f"2026-01-0{i + 1}T00:00:00"},
            "benchmarks": [{"name": "test_sort", "stats": {"median": 0.1 * (i + 1)}}],
        }
        for i in range(3)
    ]
    s = csv_json.load_measurements(json.dumps(pb).encode(), "b.json", 1)
    assert s["test_sort"].revisions == ["c0", "c1", "c2"]


def test_commits_and_components():
    c = csv_json.load_commits(
        b'[{"hash": "abc", "timestamp": "2026-01-01T00:00:00Z", "files": ["a"]}]'
    )
    assert c[0].hash == "abc" and c[0].files == ["a"]
    with pytest.raises(IngestError, match="hash"):
        csv_json.load_commits(b'[{"files": []}]')
    assert csv_json.load_components(b"t: src/\nu: [a/, b/]\n") == {"t": ["src/"], "u": ["a/", "b/"]}
    with pytest.raises(IngestError):
        csv_json.load_components(b"- a\n- b\n")


def test_http_cache_and_clients(conn):
    calls = []

    def handler(req: httpx.Request) -> httpx.Response:
        calls.append(str(req.url))
        if "bugzilla" in req.url.host:
            return httpx.Response(200, json={"bugs": [{"id": 5, "regressed_by": [1842]}]})
        if "/push/" in req.url.path:
            return httpx.Response(
                200,
                json={
                    "results": [
                        {
                            "id": 7,
                            "push_timestamp": 1700000000,
                            "revisions": [
                                {"revision": "aaa", "author": "x", "comments": "Bug 1842 - fix"}
                            ],
                        }
                    ]
                },
            )
        return httpx.Response(404)

    client = CachedClient(conn, min_interval=0, transport=httpx.MockTransport(handler))
    bz = Bugzilla(client)
    assert bz.regressed_by(5) == [1842]
    assert bz.regressed_by(5) == [1842]
    assert len(calls) == 1  # second call served from cache
    th = Treeherder(client)
    pushes = th.pushes("autoland", 6, 7)
    commits = th.push_commits("autoland", pushes[0], details=False)
    assert commits[0].hash == "aaa" and bug_ids(commits[0].message) == [1842]


def test_parse_raw_rev():
    raw = (
        "# HG changeset patch\n# User Dev <d@x>\n# Date 1705323528 0\n# Node ID abc\n"
        "Bug 1 - thing r=me\n\ndiff --git a/x/y.cpp b/x/y.cpp\n--- a/x/y.cpp\n+++ b/x/y.cpp\n"
        "@@ -1 +1,2 @@\n-old\n+for (;;) {}\n+new\n"
    )
    c = parse_raw_rev(raw, "abc")
    assert c.files == ["x/y.cpp"] and (c.lines_added, c.lines_deleted) == (2, 1)
    assert c.message.startswith("Bug 1") and c.timestamp.year == 2024
