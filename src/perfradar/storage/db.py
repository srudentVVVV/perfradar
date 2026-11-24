"""SQLite connection and schema migration."""

from __future__ import annotations

import sqlite3
from pathlib import Path

from perfradar.config import default_db_path

SCHEMA_VERSION = 1

SCHEMA = """
CREATE TABLE IF NOT EXISTS series (
    id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    source TEXT NOT NULL,
    unit TEXT,
    higher_is_worse INTEGER NOT NULL DEFAULT 1,
    component TEXT,
    meta TEXT
);
CREATE TABLE IF NOT EXISTS measurements (
    series_id TEXT NOT NULL,
    idx INTEGER NOT NULL,
    revision TEXT,
    ts TEXT,
    value REAL NOT NULL,
    PRIMARY KEY (series_id, idx)
);
CREATE TABLE IF NOT EXISTS annotations (
    series_id TEXT NOT NULL,
    idx INTEGER NOT NULL,
    annotator TEXT,
    kind TEXT
);
CREATE INDEX IF NOT EXISTS ix_annotations_series ON annotations(series_id);
CREATE TABLE IF NOT EXISTS commits (
    hash TEXT PRIMARY KEY,
    repo TEXT,
    revision TEXT,
    author TEXT,
    ts TEXT,
    message TEXT,
    files TEXT,
    lines_added INTEGER,
    lines_deleted INTEGER,
    added_text TEXT
);
CREATE TABLE IF NOT EXISTS runs (
    id TEXT PRIMARY KEY,
    created_at TEXT NOT NULL,
    kind TEXT NOT NULL,
    params TEXT,
    input_name TEXT,
    status TEXT,
    summary TEXT
);
CREATE TABLE IF NOT EXISTS run_series (
    run_id TEXT NOT NULL,
    series_id TEXT NOT NULL,
    PRIMARY KEY (run_id, series_id)
);
CREATE TABLE IF NOT EXISTS alerts (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    run_id TEXT,
    series_id TEXT NOT NULL,
    tau INTEGER,
    t_alarm INTEGER,
    effect REAL,
    p_value REAL,
    method TEXT
);
CREATE INDEX IF NOT EXISTS ix_alerts_run ON alerts(run_id);
CREATE TABLE IF NOT EXISTS rankings (
    alert_id INTEGER NOT NULL,
    commit_hash TEXT NOT NULL,
    score REAL,
    t REAL, f REAL, h REAL, d REAL,
    rank INTEGER
);
CREATE INDEX IF NOT EXISTS ix_rankings_alert ON rankings(alert_id);
CREATE TABLE IF NOT EXISTS ground_truth (
    series_id TEXT NOT NULL,
    tau INTEGER,
    culprit_hash TEXT,
    source TEXT
);
CREATE TABLE IF NOT EXISTS http_cache (
    url TEXT PRIMARY KEY,
    fetched_at TEXT,
    status INTEGER,
    body TEXT
);
"""


def connect(path: str | Path | None = None) -> sqlite3.Connection:
    """Open (and migrate) the database. ':memory:' is allowed."""
    p = str(path) if path is not None else str(default_db_path())
    if p != ":memory:":
        Path(p).parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(p, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    if p != ":memory:":
        conn.execute("PRAGMA journal_mode = WAL")
    migrate(conn)
    return conn


def migrate(conn: sqlite3.Connection) -> None:
    conn.executescript(SCHEMA)
    conn.execute(f"PRAGMA user_version = {SCHEMA_VERSION}")
    conn.commit()
