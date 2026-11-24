"""Commits from a local git repository via PyDriller (plan §3.3, option 2)."""

from __future__ import annotations

import logging
from pathlib import Path

from perfradar.core.features import FileHistory
from perfradar.ingest.csv_json import IngestError
from perfradar.models import Commit

log = logging.getLogger(__name__)
MAX_ADDED_TEXT = 50_000


def _to_commit(c, repo_name: str, with_text: bool = True) -> Commit:
    files: list[str] = []
    added_text: list[str] = []
    size = 0
    for m in c.modified_files:
        files.append(m.new_path or m.old_path)
        if with_text and size < MAX_ADDED_TEXT:
            for _, line in m.diff_parsed.get("added", []):
                added_text.append(line)
                size += len(line)
                if size >= MAX_ADDED_TEXT:
                    break
    return Commit(
        hash=c.hash,
        timestamp=c.committer_date,
        revision=c.hash,
        author=c.author.name if c.author else "",
        message=c.msg,
        files=files,
        lines_added=c.insertions,
        lines_deleted=c.deletions,
        added_lines_text="\n".join(added_text) if with_text else None,
        repo=repo_name,
    )


def commits_between(
    repo_path: str | Path, first: str | None, last: str | None, history_limit: int = 2000
) -> tuple[list[Commit], FileHistory]:
    """Commits from ``first`` to ``last`` (inclusive, chronological) plus a file-change history
    of up to ``history_limit`` earlier commits for the H feature."""
    try:
        from pydriller import Git, Repository
    except ImportError as e:  # pragma: no cover
        raise IngestError("Пакет pydriller не встановлено") from e
    path = Path(repo_path)
    if not (path / ".git").exists():
        raise IngestError(f"«{path}» не є git-репозиторієм")
    git = Git(str(path))
    try:
        first_c = git.get_commit(first) if first else None
        last_c = git.get_commit(last) if last else git.get_head()
    except Exception as e:
        raise IngestError(f"Ревізію не знайдено в репозиторії: {e}") from e
    kwargs = {"to_commit": last_c.hash, "order": "topo-order"}
    commits: list[Commit] = []
    history = FileHistory()
    older: list[Commit] = []
    in_range = first_c is None
    for c in Repository(str(path), **kwargs).traverse_commits():
        if not in_range and c.hash == first_c.hash:
            in_range = True
        if in_range:
            commits.append(_to_commit(c, path.name))
        else:
            older.append(_to_commit(c, path.name, with_text=False))
    history.add_commits(older[-history_limit:])
    history.add_commits(commits)
    commits.sort(key=lambda c: c.timestamp)
    log.info("git: %d commits in range, %d history commits", len(commits), len(older))
    return commits, history
