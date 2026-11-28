"""MongoDB Performance Test Result Dataset adapter (Zenodo 5138516, CC BY 4.0).

Written after inspecting the archive (README.md inside ``mongodb_performance_results.tgz``):

* ``expanded_metrics/time_series.bson.gz`` — one document per series, identified by
  ``project``, ``variant``, ``task``, ``test``, ``measurement``, ``args``; points in ``data[]`` with
  ``order`` (monotonic per project), ``value``, ``commit``, ``commit_date``.
* ``expanded_metrics/change_points.bson.gz`` — change points found by MongoDB's E-Divisive, with
  ``time_series_info`` (same identifier), ``order``, ``commit`` and
  ``triage.triage_status`` in {true_positive, false_positive, under_investigation, not_triaged}.
* ``suspect_points.json`` — series that mix several projects (non-monotonic dates); excluded.

Only the newer "expanded_metrics" database is used; the legacy "perf" database is ignored.
Reading needs ``pymongo`` (module ``bson``).
"""

from __future__ import annotations

import gzip
import json
import logging
from bisect import bisect_left
from collections import defaultdict
from collections.abc import Iterator
from dataclasses import dataclass, field
from pathlib import Path

log = logging.getLogger(__name__)

Key = tuple[str, str, str, str, str, str]
LABELS = ("true_positive", "false_positive", "under_investigation", "not_triaged")


def series_key(doc: dict) -> Key:
    args = doc.get("args") or {}
    args_s = json.dumps({k: args[k] for k in sorted(args)}, default=str)
    return (
        doc["project"],
        doc["variant"],
        doc["task"],
        doc["test"],
        doc["measurement"],
        args_s,
    )


@dataclass
class MongoSeries:
    key: Key
    orders: list[int]
    values: list[float]
    commits: list[str]
    truth: list[int] = field(default_factory=list)  # indices of true_positive change points
    false_cp: list[int] = field(default_factory=list)  # indices of false_positive points
    unlabeled: list[int] = field(default_factory=list)  # not_triaged / under_investigation

    @property
    def sid(self) -> str:
        p, v, t, te, m, a = self.key
        return f"mongo:{p}/{v}/{t}/{te}/{m}/{a}"

    @property
    def higher_is_worse(self) -> bool:
        m = self.key[4].lower()
        return not any(s in m for s in ("ops_per_sec", "throughput", "opspersec", "per_sec"))


def _open(path: Path):
    return gzip.open(path, "rb") if str(path).endswith(".gz") else open(path, "rb")


def read_change_points(root: Path) -> dict[Key, dict[str, list[int]]]:
    """series key -> {triage status: [orders]}."""
    import bson

    out: dict[Key, dict[str, list[int]]] = defaultdict(lambda: defaultdict(list))
    with _open(root / "expanded_metrics" / "change_points.bson.gz") as f:
        for d in bson.decode_file_iter(f):
            st = (d.get("triage") or {}).get("triage_status") or "not_triaged"
            out[series_key(d["time_series_info"])][st].append(int(d["order"]))
    return out


def read_suspects(root: Path) -> set[Key]:
    p = root / "suspect_points.json"
    if not p.exists():
        return set()
    return {series_key(d) for d in json.loads(p.read_text())}


def iter_time_series(root: Path, wanted: set[Key]) -> Iterator[tuple[Key, list[dict]]]:
    import bson

    with _open(root / "expanded_metrics" / "time_series.bson.gz") as f:
        for d in bson.decode_file_iter(f):
            k = series_key(d)
            if k in wanted:
                yield k, d.get("data") or []


def _to_index(orders: list[int], cp_orders: list[int]) -> list[int]:
    """Index of the point with that order, or the first later point (change visible there)."""
    idx = []
    for o in cp_orders:
        i = bisect_left(orders, o)
        if i < len(orders):
            idx.append(i)
    return sorted(set(idx))


def build(
    root: Path,
    min_points: int = 60,
) -> tuple[list[MongoSeries], dict[str, int]]:
    """Select series per MONGODB_PLAN.md §6 and attach labels as point indices."""
    cps = read_change_points(root)
    suspects = read_suspects(root)
    stats: dict[str, int] = defaultdict(int)
    wanted: set[Key] = set()
    for k, by in cps.items():
        if k in suspects:
            stats["excluded_suspect"] += 1
            continue
        if by.get("true_positive") or (by.get("false_positive") and not by.get("true_positive")):
            wanted.add(k)
    stats["candidate_series"] = len(wanted)
    out: list[MongoSeries] = []
    for k, data in iter_time_series(root, wanted):
        pts: dict[int, tuple[float, str]] = {}
        for p in data:
            if p.get("order") is None or p.get("value") is None:
                continue
            pts[int(p["order"])] = (float(p["value"]), str(p.get("commit") or ""))
        if len(pts) < min_points:
            stats["too_short"] += 1
            continue
        orders = sorted(pts)
        by = cps[k]
        s = MongoSeries(
            key=k,
            orders=orders,
            values=[pts[o][0] for o in orders],
            commits=[pts[o][1] for o in orders],
            truth=_to_index(orders, by.get("true_positive", [])),
            false_cp=_to_index(orders, by.get("false_positive", [])),
            unlabeled=_to_index(
                orders, by.get("not_triaged", []) + by.get("under_investigation", [])
            ),
        )
        out.append(s)
        stats["with_truth" if s.truth else "fp_only"] += 1
    stats["selected"] = len(out)
    log.info("mongodb: %s", dict(stats))
    return out, dict(stats)


def save_cache(path: Path, series: list[MongoSeries], stats: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    data = {
        "stats": stats,
        "series": [
            {
                "key": list(s.key),
                "orders": s.orders,
                "values": s.values,
                "commits": s.commits,
                "truth": s.truth,
                "false_cp": s.false_cp,
                "unlabeled": s.unlabeled,
            }
            for s in series
        ],
    }
    with gzip.open(path, "wt", encoding="utf-8") as f:
        json.dump(data, f)


def load_cache(path: Path) -> tuple[list[MongoSeries], dict]:
    with gzip.open(path, "rt", encoding="utf-8") as f:
        data = json.load(f)
    out = [
        MongoSeries(
            key=tuple(d["key"]),
            orders=d["orders"],
            values=d["values"],
            commits=d["commits"],
            truth=d["truth"],
            false_cp=d["false_cp"],
            unlabeled=d["unlabeled"],
        )
        for d in data["series"]
    ]
    return out, data["stats"]


def ingest_db(conn, series: list[MongoSeries], limit: int | None = None) -> int:
    """Store selected series in the PerfRadar DB (source "mongodb") with triage labels as
    annotations: kind ``true_positive`` / ``false_positive`` (annotator ``mongodb-triage``)."""
    from perfradar.models import Measurement, Series
    from perfradar.storage import repo

    repo.delete_series_by_source(conn, "mongodb")
    n = 0
    for s in series[:limit] if limit else series:
        p, v, t, te, m, a = s.key
        repo.upsert_series(
            conn,
            Series(
                id=s.sid,
                name=f"{te} · {m} ({v})",
                source="mongodb",
                unit=None,
                higher_is_worse=s.higher_is_worse,
                component=t,
                meta={
                    "project": p,
                    "variant": v,
                    "task": t,
                    "test": te,
                    "measurement": m,
                    "args": a,
                    "annotated": bool(s.truth),
                },
            ),
        )
        repo.replace_measurements(
            conn,
            s.sid,
            [
                Measurement(s.sid, i, s.commits[i] or None, None, val)
                for i, val in enumerate(s.values)
            ],
        )
        repo.add_annotations(
            conn,
            s.sid,
            [(i, "mongodb-triage", "true_positive") for i in s.truth]
            + [(i, "mongodb-triage", "false_positive") for i in s.false_cp],
        )
        n += 1
    conn.commit()
    return n
