"""Typer CLI — thin wrapper over perfradar.service."""

from __future__ import annotations

import logging
from pathlib import Path

import typer

from perfradar.storage import db

app = typer.Typer(
    help="PerfRadar — early detection of performance regressions.", no_args_is_help=True
)


@app.callback()
def main(
    verbose: bool = typer.Option(False, "--verbose", "-v", help="Debug logging"),
    db_path: Path = typer.Option(None, "--db", help="SQLite path (default data/perfradar.db)"),
) -> None:
    logging.basicConfig(
        level=logging.DEBUG if verbose else logging.INFO,
        format="%(levelname)s %(name)s: %(message)s",
    )
    if db_path:
        import os

        os.environ["PERFRADAR_DB"] = str(db_path)


@app.command("init-db")
def init_db() -> None:
    """Create or migrate the SQLite database."""
    conn = db.connect()
    path = conn.execute("PRAGMA database_list").fetchone()[2]
    typer.echo(f"Database ready: {path}")


if __name__ == "__main__":
    app()
