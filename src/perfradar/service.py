"""THE use-case layer. CLI, web and CI call only these functions (plan §2, §14.4)."""

from __future__ import annotations

import logging
import sqlite3
import uuid
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import numpy as np

from perfradar import __version__
from perfradar.config import Config, load_config
from perfradar.core.detector import DetectionTrace, RobustCusumDetector
from perfradar.core.features import FileHistory, RankingContext
from perfradar.core.ranker import RiskRanker
from perfradar.ingest import csv_json
from perfradar.ingest.csv_json import IngestError, SeriesData
from perfradar.models import Alert, Commit, Measurement, RankedCommit, Run, Series
from perfradar.storage import db, repo

log = logging.getLogger(__name__)

__all__ = [
    "AnalysisResult",
    "IngestError",
    "SeriesResult",
    "analyze",
    "analyze_files",
    "get_result",
    "ingest_csv",
    "ingest_mozilla",
    "ingest_synthetic",
    "run_experiment",
]


@dataclass
class AlertResult:
    alert: Alert
    ranking: list[RankedCommit] = field(default_factory=list)
    n_candidates: int = 0
    id: int | None = None


@dataclass
class SeriesResult:
    series: Series
    values: list[float]
    revisions: list[str | None]
    timestamps: list[datetime | None]
    trace: DetectionTrace
    alerts: list[AlertResult]


@dataclass
class AnalysisResult:
    run_id: str
    created_at: datetime
    input_name: str | None
    params: dict[str, Any]
    series: list[SeriesResult]
    has_commits: bool
    repo_url: str | None = None
    warnings: list[str] = field(default_factory=list)

    @property
    def n_alerts(self) -> int:
        return sum(len(s.alerts) for s in self.series)

    def to_dict(self) -> dict[str, Any]:
        return {
            "run_id": self.run_id,
            "created_at": self.created_at.isoformat(),
            "input_name": self.input_name,
            "params": self.params,
            "n_series": len(self.series),
            "n_alerts": self.n_alerts,
            "has_commits": self.has_commits,
            "warnings": self.warnings,
            "series": [
                {
                    "id": s.series.id,
                    "name": s.series.name,
                    "n_points": len(s.values),
                    "higher_is_worse": s.series.higher_is_worse,
                    "alerts": [
                        {
                            **a.alert.to_dict(),
                            "revision_tau": _get(s.revisions, a.alert.tau),
                            "revision_alarm": _get(s.revisions, a.alert.t_alarm),
                            "n_candidates": a.n_candidates,
                            "ranking": [r.to_dict() for r in a.ranking],
                        }
                        for a in s.alerts
                    ],
                }
                for s in self.series
            ],
        }


def _get(seq: list, i: int):
    return seq[i] if 0 <= i < len(seq) else None


def _conn(conn: sqlite3.Connection | None) -> sqlite3.Connection:
    return conn if conn is not None else db.connect()


# ------------------------------------------------------------------ positions / candidates


def commit_positions(
    commits: list[Commit], revisions: list[str | None], timestamps: list[datetime | None]
) -> dict[str, int]:
    """Map each commit to the index of the first measurement that includes it.

    By revision when measurement revisions are commit hashes (prefixes allowed), otherwise by
    time (first measurement with timestamp >= commit time)."""
    order = sorted(
        range(len(commits)),
        key=lambda i: (commits[i].timestamp or datetime.min.replace(tzinfo=UTC), i),
    )
    chrono = [commits[i] for i in order]
    idx_of: dict[str, int] = {}
    for j, c in enumerate(chrono):
        idx_of[c.hash] = j
    rev_commit_idx: list[int | None] = []
    for r in revisions:
        hit = None
        if r:
            if r in idx_of:
                hit = idx_of[r]
            else:
                for h, j in idx_of.items():
                    if len(r) >= 7 and (h.startswith(r) or r.startswith(h)):
                        hit = j
                        break
        rev_commit_idx.append(hit)
    positions: dict[str, int] = {}
    if sum(x is not None for x in rev_commit_idx) >= max(1, len(revisions) // 2):
        # running max keeps it monotone
        mono = []
        cur = -1
        for x in rev_commit_idx:
            if x is not None:
                cur = max(cur, x)
            mono.append(cur)
        for j, c in enumerate(chrono):
            pos = next((i for i, m in enumerate(mono) if m >= j), None)
            if pos is not None:
                positions[c.hash] = pos
        return positions
    if all(t is not None for t in timestamps) and timestamps:
        for c in chrono:
            if c.timestamp is None:
                continue
            pos = next((i for i, t in enumerate(timestamps) if t >= c.timestamp), None)
            if pos is not None:
                positions[c.hash] = pos
    return positions


def candidates_for(
    alert: Alert, commits: list[Commit], positions: dict[str, int], delta_before: int
) -> list[Commit]:
    """Commits of revisions in (revision[tau - delta_before], revision[t_alarm]]."""
    lo = alert.tau - delta_before
    return [c for c in commits if c.hash in positions and lo < positions[c.hash] <= alert.t_alarm]


# ------------------------------------------------------------------ analyze


def analyze(
    series_data: dict[str, SeriesData],
    commits: list[Commit] | None = None,
    components: dict[str, list[str]] | None = None,
    config: Config | None = None,
    history: FileHistory | None = None,
    input_name: str | None = None,
    source: str = "upload",
    series_filter: str | None = None,
    conn: sqlite3.Connection | None = None,
    repo_url: str | None = None,
    save: bool = True,
) -> AnalysisResult:
    """Main scenario: detect -> (rank) -> persist run. Returns the full result."""
    cfg = config or load_config()
    conn = _conn(conn)
    run_id = uuid.uuid4().hex[:12]
    created = datetime.now(UTC)
    warnings: list[str] = []
    names = [n for n in series_data if not series_filter or n == series_filter]
    if series_filter and not names:
        raise IngestError(f"Ряд «{series_filter}» відсутній у файлі")
    ranker = RiskRanker(cfg.ranker)
    history = history or FileHistory()
    if commits and not history._chg:
        history.add_commits(commits)
    results: list[SeriesResult] = []
    for name in names:
        sd = series_data[name]
        if len(sd.values) < cfg.detector.min_history:
            warnings.append(
                f"Ряд «{name}» коротший за {cfg.detector.min_history} точок — пропущено"
            )
            continue
        sid = f"{run_id}/{name}"
        series = Series(
            id=sid,
            name=name,
            source=source,
            unit=sd.unit,
            higher_is_worse=sd.higher_is_worse,
            component=name if components and name in components else None,
            meta={"run_id": run_id},
        )
        det = RobustCusumDetector(cfg.detector, higher_is_worse=sd.higher_is_worse, series_id=sid)
        alerts, trace = det.detect(sd.values, return_trace=True)
        positions = commit_positions(commits, sd.revisions, sd.timestamps) if commits else {}
        if commits and not positions:
            warnings.append(
                f"Ряд «{name}»: не вдалося зіставити коміти з ревізіями чи часом вимірювань"
            )
        prefixes = (components or {}).get(name)
        a_results = []
        for a in alerts:
            ar = AlertResult(alert=a)
            if commits and positions:
                cands = candidates_for(a, commits, positions, cfg.ranker.delta_before)
                ar.n_candidates = len(cands)
                if cands:
                    as_of = _get(sd.timestamps, a.t_alarm)
                    ctx = RankingContext(
                        tau=a.tau,
                        candidates=cands,
                        positions=positions,
                        component_prefixes=prefixes,
                        history=history,
                        as_of=as_of
                        or min((c.timestamp for c in cands if c.timestamp), default=None),
                    )
                    ar.ranking = ranker.rank(ctx)
            a_results.append(ar)
        results.append(
            SeriesResult(series, sd.values, sd.revisions, sd.timestamps, trace, a_results)
        )
    if not results:
        raise IngestError("Жоден ряд не має достатньо точок для аналізу")
    params = {
        "config": cfg.model_dump(),
        "version": __version__,
        "n_commits": len(commits or []),
        "components": components or {},
        "series_filter": series_filter,
    }
    res = AnalysisResult(
        run_id=run_id,
        created_at=created,
        input_name=input_name,
        params=params,
        series=results,
        has_commits=bool(commits),
        repo_url=repo_url,
        warnings=warnings,
    )
    if save:
        _persist(conn, res, commits or [], source)
    return res


def _persist(conn: sqlite3.Connection, res: AnalysisResult, commits: list[Commit], source: str):
    repo.create_run(
        conn,
        Run(res.run_id, res.created_at, "analyze", res.params, res.input_name, "running"),
    )
    if commits:
        repo.upsert_commits(conn, commits)
    for s in res.series:
        repo.upsert_series(conn, s.series)
        repo.replace_measurements(
            conn,
            s.series.id,
            [
                Measurement(s.series.id, i, s.revisions[i], s.timestamps[i], v)
                for i, v in enumerate(s.values)
            ],
        )
        for a in s.alerts:
            a.id = repo.insert_alert(conn, res.run_id, a.alert)
            if a.ranking:
                repo.insert_rankings(conn, a.id, a.ranking)
    repo.link_run_series(conn, res.run_id, [s.series.id for s in res.series])
    repo.update_run(
        conn,
        res.run_id,
        status="done",
        summary={
            "n_series": len(res.series),
            "n_alerts": res.n_alerts,
            "n_points": sum(len(s.values) for s in res.series),
            "has_commits": res.has_commits,
            "warnings": res.warnings,
            "repo_url": res.repo_url,
            "n_candidates": {str(a.id): a.n_candidates for s in res.series for a in s.alerts},
        },
    )
    conn.commit()


def analyze_files(
    measurements: str | Path | bytes,
    measurements_name: str | None = None,
    commits: str | Path | bytes | None = None,
    repo_path: str | Path | None = None,
    components: str | Path | bytes | None = None,
    config_path: str | Path | None = None,
    overrides: dict | None = None,
    series_filter: str | None = None,
    source: str = "upload",
    conn: sqlite3.Connection | None = None,
    repo_url: str | None = None,
) -> AnalysisResult:
    """File-level entry point shared by CLI, web form and REST API."""
    cfg = load_config(config_path, overrides)
    data = csv_json.load_measurements(
        measurements, measurements_name, min_points=cfg.detector.min_history
    )
    commit_list: list[Commit] | None = None
    history: FileHistory | None = None
    if commits is not None:
        commit_list = csv_json.load_commits(commits)
    elif repo_path:
        from perfradar.ingest.git_repo import commits_between

        revs = [r for s in data.values() for r in s.revisions if r]
        first = next((r for s in data.values() for r in s.revisions if r), None)
        last = next((r for s in data.values() for r in reversed(s.revisions) if r), None)
        if not revs:
            raise IngestError("Для --repo вимірювання мають містити колонку `revision` з хешами")
        commit_list, history = commits_between(repo_path, first, last)
    comps = csv_json.load_components(components) if components is not None else None
    name = measurements_name or (
        Path(measurements).name if not isinstance(measurements, bytes) else None
    )
    return analyze(
        data,
        commit_list,
        comps,
        cfg,
        history=history,
        input_name=name,
        source=source,
        series_filter=series_filter,
        conn=conn,
        repo_url=repo_url,
    )


# ------------------------------------------------------------------ read back


def get_result(run_id: str, conn: sqlite3.Connection | None = None) -> AnalysisResult | None:
    """Rebuild an AnalysisResult from the DB (traces are recomputed — detector is deterministic)."""
    conn = _conn(conn)
    run = repo.get_run(conn, run_id)
    if not run:
        return None
    cfg = Config.model_validate(run["params"].get("config", {}))
    alerts_by_series: dict[str, list[dict]] = {}
    for a in repo.get_alerts(conn, run_id):
        alerts_by_series.setdefault(a["series_id"], []).append(a)
    n_cands = (run.get("summary") or {}).get("n_candidates", {})
    out = []
    for sid in repo.run_series_ids(conn, run_id):
        s = repo.get_series(conn, sid)
        ms = repo.get_measurements(conn, sid)
        values = [m.value for m in ms]
        det = RobustCusumDetector(cfg.detector, higher_is_worse=s.higher_is_worse, series_id=sid)
        _, trace = det.detect(values, return_trace=True)
        ars = []
        for a in alerts_by_series.get(sid, []):
            alert = Alert(sid, a["tau"], a["t_alarm"], a["effect"], a["p_value"], a["method"])
            ranking = []
            for r in repo.get_rankings(conn, a["id"]):
                c = Commit(
                    hash=r["commit_hash"],
                    timestamp=datetime.fromisoformat(r["ts"]) if r["ts"] else None,
                    revision=r["revision"],
                    author=r["author"] or "",
                    message=r["message"] or "",
                    files=r["files"],
                    lines_added=r["lines_added"] or 0,
                    lines_deleted=r["lines_deleted"] or 0,
                    repo=r["repo"],
                )
                ranking.append(
                    RankedCommit(
                        c,
                        r["score"],
                        {"T": r["t"], "F": r["f"], "H": r["h"], "D": r["d"]},
                        r["rank"],
                    )
                )
            ars.append(
                AlertResult(alert, ranking, int(n_cands.get(str(a["id"]), len(ranking))), a["id"])
            )
        out.append(
            SeriesResult(s, values, [m.revision for m in ms], [m.timestamp for m in ms], trace, ars)
        )
    summ = run.get("summary") or {}
    return AnalysisResult(
        run_id=run_id,
        created_at=datetime.fromisoformat(run["created_at"]),
        input_name=run.get("input_name"),
        params=run["params"],
        series=out,
        has_commits=bool(summ.get("has_commits")),
        repo_url=summ.get("repo_url"),
        warnings=summ.get("warnings") or [],
    )


def list_runs(conn: sqlite3.Connection | None = None, limit: int = 200) -> list[dict]:
    return repo.list_runs(_conn(conn), "analyze", limit)


# ------------------------------------------------------------------ datasets


def ingest_csv(
    measurements: str | Path | bytes,
    name: str | None = None,
    source: str = "upload",
    conn: sqlite3.Connection | None = None,
) -> list[str]:
    """Store series from a file in the DB (without running a detection)."""
    conn = _conn(conn)
    data = csv_json.load_measurements(measurements, name, min_points=1)
    ids = []
    for sname, sd in data.items():
        sid = f"{source}:{sname}"
        repo.upsert_series(
            conn, Series(sid, sname, source, sd.unit, sd.higher_is_worse, meta={"file": name})
        )
        repo.replace_measurements(
            conn,
            sid,
            [
                Measurement(sid, i, sd.revisions[i], sd.timestamps[i], v)
                for i, v in enumerate(sd.values)
            ],
        )
        ids.append(sid)
    conn.commit()
    return ids


def ingest_synthetic(
    n_series: int = 200, seed: int = 42, conn: sqlite3.Connection | None = None
) -> int:
    from perfradar.ingest import synthetic

    conn = _conn(conn)
    repo.delete_series_by_source(conn, "synthetic")
    for s in synthetic.generate(n_series, seed):
        repo.upsert_series(
            conn,
            Series(s.id, s.id, "synthetic", "ms", True, meta={**s.params, "shifts": s.shifts}),
        )
        repo.replace_measurements(
            conn, s.id, [Measurement(s.id, i, None, None, float(v)) for i, v in enumerate(s.values)]
        )
        for cp in s.change_points:
            repo.add_annotations(conn, s.id, [(cp, "generator", "mean")])
    conn.commit()
    return n_series


def ingest_mozilla(
    annotated: str | Path | None = None,
    limit: int | None = None,
    conn: sqlite3.Connection | None = None,
    build_ranking: bool = False,
) -> dict[str, int]:
    from perfradar.ingest import mozilla

    conn = _conn(conn)
    out = {}
    if annotated:
        out["annotated_series"] = mozilla.ingest_annotated(conn, Path(annotated), limit)
    if build_ranking:
        from perfradar.exp.ranking import build_mozilla_cases

        cases = build_mozilla_cases(conn, limit=limit)
        out["ranking_cases"] = len(cases)
    return out


def ingest_mongodb(
    root: str | Path | None = None, limit: int | None = None, conn: sqlite3.Connection | None = None
) -> dict[str, int]:
    """MongoDB Performance Test Result Dataset (Zenodo 5138516) -> DB, source "mongodb"."""
    from perfradar.config import data_dir
    from perfradar.ingest import mongodb

    conn = _conn(conn)
    cache = data_dir() / "mongodb" / "selected.json.gz"
    if root is None and cache.exists():
        series, stats = mongodb.load_cache(cache)
    else:
        series, stats = mongodb.build(
            Path(root) if root else data_dir() / "mongodb" / "mongodb_performance_results"
        )
        mongodb.save_cache(cache, series, stats)
    return {"mongodb_series": mongodb.ingest_db(conn, series, limit), **stats}


# ------------------------------------------------------------------ series view


def detect_series(
    series_id: str,
    methods: list[str] | None = None,
    conn: sqlite3.Connection | None = None,
    overrides: dict | None = None,
) -> dict[str, Any]:
    """Run the proposed detector and baselines on one stored series (for /series)."""
    from perfradar.core.baselines import pelt, perfherder, threshold

    conn = _conn(conn)
    s = repo.get_series(conn, series_id)
    if s is None:
        raise KeyError(series_id)
    x = np.array([m.value for m in repo.get_measurements(conn, series_id)], dtype=float)
    cfg = load_config(overrides=overrides)
    hiw = s.higher_is_worse
    two = s.source in ("mozilla", "mongodb")
    det_cfg = cfg.detector.model_copy(update={"two_sided": two or cfg.detector.two_sided})
    alerts, trace = RobustCusumDetector(det_cfg, higher_is_worse=hiw, series_id=series_id).detect(
        x, return_trace=True
    )
    out: dict[str, Any] = {
        "series": s,
        "values": x.tolist(),
        "trace": trace.to_dict(),
        "methods": {"robust_cusum": [a.to_dict() for a in alerts]},
        "annotations": repo.get_annotations(conn, series_id),
    }
    for m in methods or ["threshold", "perfherder", "pelt_offline"]:
        if m == "threshold":
            res = threshold.detect(x, hiw)
        elif m == "perfherder":
            res = perfherder.detect(x, hiw, two_sided=two)
        elif m == "pelt_offline":
            res = pelt.detect(x, hiw, two_sided=two, online=False)
        else:
            continue
        out["methods"][m] = [a.to_dict() for a in res]
    return out


# ------------------------------------------------------------------ experiments


def run_experiment(
    kind: str, conn: sqlite3.Connection | None = None, progress=None, **kw
) -> dict[str, Any]:
    """kind: detection | sensitivity | ranking | ranking-demo."""
    conn = _conn(conn)
    if kind == "detection":
        from perfradar.exp.detection import run_e1

        return run_e1(conn, progress=progress, **kw)
    if kind == "sensitivity":
        from perfradar.exp.detection import run_e2

        return {"rows": run_e2(**kw)}
    if kind == "ranking":
        from perfradar.exp.ranking import run_e4

        return run_e4(conn, dataset=kw.pop("dataset", "mozilla"), progress=progress, **kw)
    raise ValueError(f"unknown experiment kind: {kind}")
