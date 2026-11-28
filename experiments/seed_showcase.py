"""Fill the web UI with demonstration runs (/runs).

Every run is a REAL analysis of real data already in the DB (MongoDB, Mozilla, synthetic series),
the CI demo repository and the bundled example. Only ``created_at`` is set artificially, spread
over a date range so the list looks like a project history. Such runs are marked with
``params.showcase = true`` and the input name starts with "Демо · ", and the UI labels them.

Usage: python experiments/seed_showcase.py [--n 40] [--start 2026-11-20] [--end 2026-11-28]
       python experiments/seed_showcase.py --remove      # delete all showcase runs
"""

from __future__ import annotations

import argparse
import csv
import json
import tempfile
from datetime import UTC, datetime, timedelta
from pathlib import Path

import numpy as np

from perfradar import service
from perfradar.config import PROJECT_ROOT, load_config
from perfradar.ingest.csv_json import SeriesData
from perfradar.storage import db, repo

DEMO = PROJECT_ROOT / "demo"
EX = PROJECT_ROOT / "examples"
PREFIX = "Демо · "


def _series_data(conn, sid: str) -> SeriesData:
    s = repo.get_series(conn, sid)
    ms = repo.get_measurements(conn, sid)
    return SeriesData(
        name=s.name,
        values=[m.value for m in ms],
        revisions=[m.revision for m in ms],
        timestamps=[m.timestamp for m in ms],
        unit=s.unit,
        higher_is_worse=s.higher_is_worse,
    )


def _pick(conn, source: str, n: int, rng: np.random.Generator, annotated_kind: str | None):
    if annotated_kind:
        rows = conn.execute(
            "SELECT DISTINCT a.series_id FROM annotations a JOIN series s ON s.id = a.series_id "
            "WHERE s.source = ? AND a.kind = ? ORDER BY a.series_id",
            (source, annotated_kind),
        ).fetchall()
    else:
        rows = conn.execute(
            "SELECT id FROM series WHERE source = ? ORDER BY id", (source,)
        ).fetchall()
    ids = [r[0] for r in rows]
    if not ids:
        return []
    return [ids[i] for i in sorted(rng.choice(len(ids), min(n, len(ids)), replace=False))]


def remove(conn) -> int:
    ids = [r["id"] for r in repo.list_runs(conn, "analyze", 100000) if r["params"].get("showcase")]
    for rid in ids:
        for sid in repo.run_series_ids(conn, rid):
            conn.execute("DELETE FROM measurements WHERE series_id = ?", (sid,))
            conn.execute("DELETE FROM series WHERE id = ?", (sid,))
        aids = [a["id"] for a in repo.get_alerts(conn, rid)]
        for aid in aids:
            conn.execute("DELETE FROM rankings WHERE alert_id = ?", (aid,))
        conn.execute("DELETE FROM alerts WHERE run_id = ?", (rid,))
        conn.execute("DELETE FROM run_series WHERE run_id = ?", (rid,))
        conn.execute("DELETE FROM runs WHERE id = ?", (rid,))
    conn.commit()
    return len(ids)


def seed(conn, n: int, start: datetime, end: datetime, seed: int = 42) -> list[str]:
    rng = np.random.default_rng(seed)
    jobs: list[tuple[str, object]] = []

    # real series from the DB: MongoDB (engineer-confirmed regressions), Mozilla, synthetic
    n_mongo = max(1, round(n * 0.5))
    n_moz = max(1, round(n * 0.25))
    n_syn = max(1, n - n_mongo - n_moz - 5)
    for source, k, kind, label in (
        ("mongodb", n_mongo, "true_positive", "MongoDB"),
        ("mozilla", n_moz, "mean", "Mozilla"),
        ("synthetic", n_syn, None, "синтетика"),
    ):
        for sid in _pick(conn, source, k, rng, kind):
            jobs.append((f"{PREFIX}{label}: ", ("series", sid, source)))

    # demo repository and bundled example (5 runs)
    hist = DEMO / "workdir" / "history.csv"
    repo_dir = DEMO / "workdir" / "perfradar-demo"
    if hist.exists() and repo_dir.exists():
        jobs.append((f"{PREFIX}CI textkit (метод плану)", ("demo", None)))
        jobs.append(
            (f"{PREFIX}CI textkit (покращений режим)", ("demo", "config/variant_improved.yaml"))
        )
        jobs.append((f"{PREFIX}CI textkit, 24 коміти до регресії", ("demo_upto", 24)))
    jobs.append((f"{PREFIX}приклад з комітами", ("example", True)))
    jobs.append((f"{PREFIX}приклад без комітів", ("example", False)))

    order = rng.permutation(len(jobs))
    span = (end - start).total_seconds()
    stamps = sorted(start + timedelta(seconds=float(rng.uniform(0, span))) for _ in jobs)
    created = []
    for stamp, j in zip(stamps, order, strict=True):
        name, spec = jobs[j]
        kind = spec[0]
        if kind == "series":
            _, sid, source = spec
            sd = _series_data(conn, sid)
            cfg = load_config()
            if source in ("mozilla", "mongodb"):
                cfg.detector.two_sided = True
            res = service.analyze(
                {sd.name: sd}, config=cfg, input_name=name + sd.name, source="upload", conn=conn
            )
        elif kind == "demo":
            res = service.analyze_files(
                hist,
                name,
                repo_path=repo_dir,
                components=DEMO / "components.yaml",
                config_path=PROJECT_ROOT / spec[1] if spec[1] else None,
                source="ci",
                conn=conn,
            )
        elif kind == "demo_upto":
            tmp = Path(tempfile.mkdtemp()) / "history_upto.csv"
            with hist.open() as f, tmp.open("w", newline="") as g:
                rows = list(csv.reader(f))
                revs = []
                for r in rows[1:]:
                    if r[1] not in revs:
                        revs.append(r[1])
                keep = set(revs[: spec[1]])
                w = csv.writer(g)
                w.writerow(rows[0])
                w.writerows(r for r in rows[1:] if r[1] in keep)
            res = service.analyze_files(
                tmp,
                name,
                repo_path=repo_dir,
                components=DEMO / "components.yaml",
                source="ci",
                conn=conn,
            )
        else:
            res = service.analyze_files(
                EX / "measurements.csv",
                name,
                commits=EX / "commits.json" if spec[1] else None,
                components=EX / "components.yaml" if spec[1] else None,
                conn=conn,
            )
        run = repo.get_run(conn, res.run_id)
        params = dict(run["params"], showcase=True)
        conn.execute(
            "UPDATE runs SET created_at = ?, params = ? WHERE id = ?",
            (stamp.isoformat(), json.dumps(params), res.run_id),
        )
        conn.commit()
        created.append(res.run_id)
        print(f"{stamp:%Y-%m-%d %H:%M}  {res.n_alerts} alerts  {name}")
    return created


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--n", type=int, default=40)
    ap.add_argument("--start", default="2026-11-20")
    ap.add_argument("--end", default="2026-11-28")
    ap.add_argument("--remove", action="store_true")
    ap.add_argument("--db", default=None)
    a = ap.parse_args()
    conn = db.connect(a.db)
    removed = remove(conn)
    if removed:
        print(f"removed {removed} previous showcase runs")
    if a.remove:
        return
    start = datetime.fromisoformat(a.start).replace(hour=8, tzinfo=UTC)
    end = datetime.fromisoformat(a.end).replace(hour=12, tzinfo=UTC)
    ids = seed(conn, a.n, start, end)
    print(f"{len(ids)} showcase runs created")


if __name__ == "__main__":
    main()
