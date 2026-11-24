"""Mozilla data adapters (plan §6.2), written after inspecting the real files.

Annotated set (Zenodo 20382322, ``dataset.zip`` -> ``<id>/``):
  * ``timeseries.zip`` -> ``timeseries/<signature_id>.json`` in TCPDBench format:
    ``{"n_obs", "time": {"raw": ["%Y-%m-%d %H:%M:%S", ...]}, "series": [{"raw": [...]}]}``
  * ``timeseries_attributes_polished.json``: ``{signature_id: {lower_is_better, measurement_unit,
    repository, suite, test, platform, framework, ...}}``
  * ``annotations_anonymized.csv``: DatasetName, UserID, AnnotationIndex, AnnotationType
    (``mean`` | ``variance`` | ``mean_variance`` | ``no_cp`` with empty index ...)
  * ``tasks_anonymized.csv``: TaskID, DatasetName, Difficulty, TimeSpent, Problem, UserID
    (the set of annotators per series; an annotator may have found no change point).

Full set (Zenodo 15465568): ``alerts_data.csv`` (one row per alert; summary columns prefixed
``alert_summary_``), ``bugs_data.csv`` and ``timeseries-data.zip`` with one CSV per signature
under ``timeseries_data/<repository>/<signature_id>_timeseries_data.csv``.
"""

from __future__ import annotations

import csv
import io
import json
import logging
import sqlite3
import zipfile
from collections import defaultdict
from datetime import datetime
from pathlib import Path

from perfradar.models import Measurement, Series
from perfradar.storage import repo

log = logging.getLogger(__name__)

MEAN_KINDS = {"mean", "mean_variance"}  # variance-only annotations are excluded (plan §4.3)


def _find_annotated_root(path: Path) -> Path:
    """Accept the directory that contains annotations_anonymized.csv, or any parent of it."""
    path = Path(path)
    if (path / "annotations_anonymized.csv").exists():
        return path
    hits = list(path.rglob("annotations_anonymized.csv"))
    if not hits:
        raise FileNotFoundError(f"annotations_anonymized.csv not found under {path}")
    return hits[0].parent


def read_annotated(path: Path, limit: int | None = None):
    """Yield (signature_id, attrs, timestamps, values, annotations_by_user, annotators)."""
    root = _find_annotated_root(path)
    attrs = json.loads((root / "timeseries_attributes_polished.json").read_text())

    annotators: dict[str, set[str]] = defaultdict(set)
    with (root / "tasks_anonymized.csv").open(newline="") as f:
        for r in csv.DictReader(f):
            annotators[r["DatasetName"]].add(r["UserID"])

    ann: dict[str, dict[str, list[tuple[int, str]]]] = defaultdict(lambda: defaultdict(list))
    with (root / "annotations_anonymized.csv").open(newline="") as f:
        for r in csv.DictReader(f):
            ds, user = r["DatasetName"], r["UserID"]
            annotators[ds].add(user)
            idx = r["AnnotationIndex"]
            if not idx or not idx.lstrip("-").isdigit():
                continue  # "no_cp" rows
            ann[ds][user].append((int(idx), r["AnnotationType"]))

    ts_dir = root / "timeseries"
    zpath = root / "timeseries.zip"
    if ts_dir.exists():
        files = {p.stem: p.read_bytes for p in sorted(ts_dir.glob("*.json"))}
    elif zpath.exists():
        z = zipfile.ZipFile(zpath)
        files = {
            Path(n).stem: (lambda n=n: z.read(n))
            for n in sorted(z.namelist())
            if n.startswith("timeseries/") and n.endswith(".json")
        }
    else:
        raise FileNotFoundError(f"no timeseries/ or timeseries.zip in {root}")

    for i, (sig, reader) in enumerate(sorted(files.items())):
        if limit is not None and i >= limit:
            break
        d = json.loads(reader())
        values = [float(v) for v in d["series"][0]["raw"]]
        times = [datetime.strptime(t, "%Y-%m-%d %H:%M:%S") for t in d["time"]["raw"]]
        yield sig, attrs.get(sig, {}), times, values, ann.get(sig, {}), sorted(annotators[sig])


def ingest_annotated(conn: sqlite3.Connection, path: Path, limit: int | None = None) -> int:
    n = 0
    for sig, attrs, times, values, ann, annotators in read_annotated(path, limit):
        sid = f"moz-{sig}"
        name = (
            " / ".join(str(attrs[k]) for k in ("suite", "test", "platform") if attrs.get(k)) or sig
        )
        repo.upsert_series(
            conn,
            Series(
                id=sid,
                name=name,
                source="mozilla",
                unit=attrs.get("measurement_unit"),
                higher_is_worse=bool(attrs.get("lower_is_better", True)),
                component=attrs.get("suite"),
                meta={
                    "signature_id": sig,
                    "annotated": True,
                    "annotators": annotators,
                    "repository": attrs.get("repository"),
                    "platform": attrs.get("platform"),
                    "framework": attrs.get("framework"),
                },
            ),
        )
        repo.replace_measurements(
            conn,
            sid,
            [
                Measurement(sid, i, None, t, v)
                for i, (t, v) in enumerate(zip(times, values, strict=True))
            ],
        )
        conn.execute("DELETE FROM annotations WHERE series_id=?", (sid,))
        repo.add_annotations(
            conn, sid, [(idx, user, kind) for user, pts in ann.items() for idx, kind in pts]
        )
        n += 1
    conn.commit()
    log.info("ingested %d annotated Mozilla series", n)
    return n


def mean_annotations(conn: sqlite3.Connection, series_id: str) -> dict[str, list[int]]:
    """Annotations of mean-level changes per annotator; annotators with none map to []."""
    s = repo.get_series(conn, series_id)
    users = (s.meta.get("annotators") if s else None) or []
    out: dict[str, list[int]] = {u: [] for u in users}
    for idx, user, kind in repo.get_annotations(conn, series_id):
        if kind in MEAN_KINDS:
            out.setdefault(user, []).append(idx)
    return out


# ------------------------------------------------------------------ full dataset (alerts)


def read_timeseries_csv(zip_path: Path, repository: str, signature_id: int | str) -> list[dict]:
    """Read one signature CSV from timeseries-data.zip without extracting the archive."""
    z = zipfile.ZipFile(zip_path)
    suffix = f"/{signature_id}_timeseries_data.csv"
    names = [n for n in z.namelist() if n.endswith(suffix)]
    preferred = [n for n in names if f"/{repository}" in n]
    if not names:
        return []
    with z.open((preferred or names)[0]) as f:
        return list(csv.DictReader(io.TextIOWrapper(f, encoding="utf-8")))
