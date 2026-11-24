"""CRUD helpers over the SQLite schema."""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Iterable
from datetime import datetime
from typing import Any

from perfradar.models import Alert, Commit, Measurement, RankedCommit, Run, Series


def _dt(s: str | None) -> datetime | None:
    return datetime.fromisoformat(s) if s else None


def _iso(d: datetime | None) -> str | None:
    return d.isoformat() if d else None


# ---------------------------------------------------------------- series


def upsert_series(conn: sqlite3.Connection, s: Series) -> None:
    conn.execute(
        "INSERT OR REPLACE INTO series(id, name, source, unit, higher_is_worse, component, meta)"
        " VALUES (?,?,?,?,?,?,?)",
        (s.id, s.name, s.source, s.unit, int(s.higher_is_worse), s.component, json.dumps(s.meta)),
    )


def replace_measurements(
    conn: sqlite3.Connection, series_id: str, ms: Iterable[Measurement]
) -> None:
    conn.execute("DELETE FROM measurements WHERE series_id = ?", (series_id,))
    conn.executemany(
        "INSERT INTO measurements(series_id, idx, revision, ts, value) VALUES (?,?,?,?,?)",
        [(m.series_id, m.idx, m.revision, _iso(m.timestamp), m.value) for m in ms],
    )


def _row_series(r: sqlite3.Row) -> Series:
    return Series(
        id=r["id"],
        name=r["name"],
        source=r["source"],
        unit=r["unit"],
        higher_is_worse=bool(r["higher_is_worse"]),
        component=r["component"],
        meta=json.loads(r["meta"] or "{}"),
    )


def get_series(conn: sqlite3.Connection, series_id: str) -> Series | None:
    r = conn.execute("SELECT * FROM series WHERE id = ?", (series_id,)).fetchone()
    return _row_series(r) if r else None


def list_series(
    conn: sqlite3.Connection,
    source: str | None = None,
    query: str | None = None,
    limit: int = 500,
    offset: int = 0,
) -> list[dict[str, Any]]:
    sql = (
        "SELECT s.*, (SELECT COUNT(*) FROM measurements m WHERE m.series_id = s.id) AS n,"
        " (SELECT COUNT(*) FROM annotations a WHERE a.series_id = s.id) AS n_ann"
        " FROM series s WHERE 1=1"
    )
    args: list[Any] = []
    if source:
        sql += " AND s.source = ?"
        args.append(source)
    if query:
        sql += " AND (s.name LIKE ? OR s.id LIKE ?)"
        args += [f"%{query}%", f"%{query}%"]
    sql += " ORDER BY s.source, s.id LIMIT ? OFFSET ?"
    args += [limit, offset]
    out = []
    for r in conn.execute(sql, args):
        d = dict(r)
        d["meta"] = json.loads(d["meta"] or "{}")
        d["higher_is_worse"] = bool(d["higher_is_worse"])
        out.append(d)
    return out


def series_ids(conn: sqlite3.Connection, source: str | None = None) -> list[str]:
    if source:
        rows = conn.execute("SELECT id FROM series WHERE source=? ORDER BY id", (source,))
    else:
        rows = conn.execute("SELECT id FROM series ORDER BY id")
    return [r[0] for r in rows]


def get_measurements(conn: sqlite3.Connection, series_id: str) -> list[Measurement]:
    rows = conn.execute(
        "SELECT * FROM measurements WHERE series_id = ? ORDER BY idx", (series_id,)
    ).fetchall()
    return [
        Measurement(r["series_id"], r["idx"], r["revision"], _dt(r["ts"]), r["value"]) for r in rows
    ]


def delete_series_by_source(conn: sqlite3.Connection, source: str) -> None:
    ids = series_ids(conn, source)
    for sid in ids:
        conn.execute("DELETE FROM measurements WHERE series_id=?", (sid,))
        conn.execute("DELETE FROM annotations WHERE series_id=?", (sid,))
        conn.execute("DELETE FROM ground_truth WHERE series_id=?", (sid,))
    conn.execute("DELETE FROM series WHERE source=?", (source,))


# ---------------------------------------------------------------- annotations


def add_annotations(
    conn: sqlite3.Connection, series_id: str, items: Iterable[tuple[int, str, str]]
) -> None:
    conn.executemany(
        "INSERT INTO annotations(series_id, idx, annotator, kind) VALUES (?,?,?,?)",
        [(series_id, idx, ann, kind) for idx, ann, kind in items],
    )


def get_annotations(conn: sqlite3.Connection, series_id: str) -> list[tuple[int, str, str]]:
    rows = conn.execute(
        "SELECT idx, annotator, kind FROM annotations WHERE series_id=? ORDER BY idx",
        (series_id,),
    )
    return [(r[0], r[1], r[2]) for r in rows]


def add_ground_truth(
    conn: sqlite3.Connection, series_id: str, tau: int | None, culprit: str | None, source: str
) -> None:
    conn.execute(
        "INSERT INTO ground_truth(series_id, tau, culprit_hash, source) VALUES (?,?,?,?)",
        (series_id, tau, culprit, source),
    )


def get_ground_truth(conn: sqlite3.Connection, series_id: str) -> list[dict[str, Any]]:
    rows = conn.execute("SELECT * FROM ground_truth WHERE series_id=?", (series_id,))
    return [dict(r) for r in rows]


# ---------------------------------------------------------------- commits


def upsert_commits(conn: sqlite3.Connection, commits: Iterable[Commit]) -> None:
    conn.executemany(
        "INSERT OR REPLACE INTO commits(hash, repo, revision, author, ts, message, files,"
        " lines_added, lines_deleted, added_text) VALUES (?,?,?,?,?,?,?,?,?,?)",
        [
            (
                c.hash,
                c.repo,
                c.revision,
                c.author,
                _iso(c.timestamp),
                c.message,
                json.dumps(c.files),
                c.lines_added,
                c.lines_deleted,
                c.added_lines_text,
            )
            for c in commits
        ],
    )


def _row_commit(r: sqlite3.Row) -> Commit:
    return Commit(
        hash=r["hash"],
        repo=r["repo"],
        revision=r["revision"],
        author=r["author"] or "",
        timestamp=_dt(r["ts"]),
        message=r["message"] or "",
        files=json.loads(r["files"] or "[]"),
        lines_added=r["lines_added"] or 0,
        lines_deleted=r["lines_deleted"] or 0,
        added_lines_text=r["added_text"],
    )


def get_commits(conn: sqlite3.Connection, hashes: Iterable[str]) -> dict[str, Commit]:
    out: dict[str, Commit] = {}
    hs = list(hashes)
    for i in range(0, len(hs), 500):
        chunk = hs[i : i + 500]
        q = ",".join("?" * len(chunk))
        for r in conn.execute(f"SELECT * FROM commits WHERE hash IN ({q})", chunk):
            out[r["hash"]] = _row_commit(r)
    return out


# ---------------------------------------------------------------- runs


def create_run(conn: sqlite3.Connection, run: Run) -> None:
    conn.execute(
        "INSERT INTO runs(id, created_at, kind, params, input_name, status) VALUES (?,?,?,?,?,?)",
        (
            run.id,
            _iso(run.created_at),
            run.kind,
            json.dumps(run.params),
            run.input_name,
            run.status,
        ),
    )


def update_run(
    conn: sqlite3.Connection,
    run_id: str,
    status: str | None = None,
    summary: dict | None = None,
) -> None:
    if status is not None:
        conn.execute("UPDATE runs SET status=? WHERE id=?", (status, run_id))
    if summary is not None:
        conn.execute("UPDATE runs SET summary=? WHERE id=?", (json.dumps(summary), run_id))


def link_run_series(conn: sqlite3.Connection, run_id: str, series_ids_: Iterable[str]) -> None:
    conn.executemany(
        "INSERT OR IGNORE INTO run_series(run_id, series_id) VALUES (?,?)",
        [(run_id, s) for s in series_ids_],
    )


def run_series_ids(conn: sqlite3.Connection, run_id: str) -> list[str]:
    rows = conn.execute("SELECT series_id FROM run_series WHERE run_id=? ORDER BY rowid", (run_id,))
    return [r[0] for r in rows]


def _row_run(r: sqlite3.Row) -> dict[str, Any]:
    d = dict(r)
    d["params"] = json.loads(d["params"] or "{}")
    d["summary"] = json.loads(d["summary"] or "{}")
    return d


def get_run(conn: sqlite3.Connection, run_id: str) -> dict[str, Any] | None:
    r = conn.execute("SELECT * FROM runs WHERE id=?", (run_id,)).fetchone()
    return _row_run(r) if r else None


def list_runs(conn: sqlite3.Connection, kind: str | None = None, limit: int = 200) -> list[dict]:
    if kind:
        rows = conn.execute(
            "SELECT * FROM runs WHERE kind=? ORDER BY created_at DESC LIMIT ?", (kind, limit)
        )
    else:
        rows = conn.execute("SELECT * FROM runs ORDER BY created_at DESC LIMIT ?", (limit,))
    return [_row_run(r) for r in rows]


def insert_alert(conn: sqlite3.Connection, run_id: str, a: Alert) -> int:
    cur = conn.execute(
        "INSERT INTO alerts(run_id, series_id, tau, t_alarm, effect, p_value, method)"
        " VALUES (?,?,?,?,?,?,?)",
        (run_id, a.series_id, a.tau, a.t_alarm, a.effect, a.p_value, a.method),
    )
    return int(cur.lastrowid)


def insert_rankings(conn: sqlite3.Connection, alert_id: int, ranked: list[RankedCommit]) -> None:
    conn.executemany(
        "INSERT INTO rankings(alert_id, commit_hash, score, t, f, h, d, rank)"
        " VALUES (?,?,?,?,?,?,?,?)",
        [
            (
                alert_id,
                rc.commit.hash,
                rc.score,
                rc.components.get("T"),
                rc.components.get("F"),
                rc.components.get("H"),
                rc.components.get("D"),
                rc.rank,
            )
            for rc in ranked
        ],
    )


def get_alerts(conn: sqlite3.Connection, run_id: str) -> list[dict[str, Any]]:
    rows = conn.execute("SELECT * FROM alerts WHERE run_id=? ORDER BY series_id, tau", (run_id,))
    return [dict(r) for r in rows]


def get_rankings(conn: sqlite3.Connection, alert_id: int) -> list[dict[str, Any]]:
    rows = conn.execute(
        "SELECT r.*, c.author, c.ts, c.message, c.files, c.lines_added, c.lines_deleted,"
        " c.revision, c.repo FROM rankings r LEFT JOIN commits c ON c.hash = r.commit_hash"
        " WHERE r.alert_id=? ORDER BY r.rank",
        (alert_id,),
    )
    out = []
    for r in rows:
        d = dict(r)
        d["files"] = json.loads(d["files"] or "[]")
        out.append(d)
    return out


# ---------------------------------------------------------------- http cache


def cache_get(conn: sqlite3.Connection, url: str) -> tuple[int, str] | None:
    r = conn.execute("SELECT status, body FROM http_cache WHERE url=?", (url,)).fetchone()
    return (r[0], r[1]) if r else None


def cache_put(conn: sqlite3.Connection, url: str, status: int, body: str) -> None:
    conn.execute(
        "INSERT OR REPLACE INTO http_cache(url, fetched_at, status, body) VALUES (?,?,?,?)",
        (url, datetime.now().isoformat(), status, body),
    )
    conn.commit()
