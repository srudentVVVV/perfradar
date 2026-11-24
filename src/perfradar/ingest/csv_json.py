"""Loading user files (plan §3.3): measurements CSV/JSON/pytest-benchmark, commits, components.

Validation messages are in Ukrainian because they are shown in the UI as-is.
"""

from __future__ import annotations

import csv
import io
import json
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import yaml

from perfradar.models import Commit

MIN_POINTS = 10


class IngestError(ValueError):
    """User-facing validation error."""


@dataclass
class SeriesData:
    name: str
    values: list[float] = field(default_factory=list)
    revisions: list[str | None] = field(default_factory=list)
    timestamps: list[datetime | None] = field(default_factory=list)
    unit: str | None = None
    higher_is_worse: bool = True


def parse_ts(v: Any) -> datetime | None:
    if v is None or v == "":
        return None
    if isinstance(v, int | float):
        return datetime.fromtimestamp(float(v), tz=UTC)
    s = str(v).strip()
    try:
        d = datetime.fromisoformat(s.replace("Z", "+00:00"))
    except ValueError as e:
        raise IngestError(f"Некоректна дата/час: «{s}» (очікується ISO 8601)") from e
    return d if d.tzinfo else d.replace(tzinfo=UTC)


def _read(src: str | Path | bytes) -> str:
    if isinstance(src, bytes):
        try:
            return src.decode("utf-8-sig")
        except UnicodeDecodeError as e:
            raise IngestError("Файл має бути в кодуванні UTF-8") from e
    return Path(src).read_text(encoding="utf-8-sig")


def _rows_to_series(rows: list[dict[str, Any]], source_desc: str) -> dict[str, SeriesData]:
    if not rows:
        raise IngestError(f"{source_desc}: файл не містить жодного рядка даних")
    cols = {k.strip().lower() for k in rows[0] if k}
    for need in ("series", "value"):
        if need not in cols:
            raise IngestError(
                f"Колонка `{need}` відсутня (потрібні: series, revision, timestamp, value)"
            )
    out: dict[str, SeriesData] = {}
    order: dict[str, list[tuple[int, datetime | None]]] = {}
    for i, raw in enumerate(rows, start=2):
        r = {(k or "").strip().lower(): v for k, v in raw.items()}
        name = str(r.get("series") or "").strip()
        if not name:
            raise IngestError(f"Рядок {i}: порожня назва ряду (`series`)")
        try:
            val = float(r.get("value"))
        except (TypeError, ValueError) as e:
            raise IngestError(f"Рядок {i}: значення `value` не є числом: «{r.get('value')}»") from e
        if val != val:  # NaN
            raise IngestError(f"Рядок {i}: значення `value` не є числом")
        s = out.setdefault(name, SeriesData(name))
        if r.get("unit"):
            s.unit = str(r["unit"])
        if "higher_is_worse" in r and r["higher_is_worse"] not in (None, ""):
            s.higher_is_worse = str(r["higher_is_worse"]).strip().lower() in ("1", "true", "yes")
        rev = r.get("revision")
        ts = parse_ts(r.get("timestamp"))
        s.values.append(val)
        s.revisions.append(str(rev).strip() if rev not in (None, "") else None)
        s.timestamps.append(ts)
        order.setdefault(name, []).append((i, ts))
    # chronological order: by timestamp when every row of the series has one (stable)
    for s in out.values():
        if s.timestamps and all(t is not None for t in s.timestamps):
            idx = sorted(range(len(s.values)), key=lambda k: s.timestamps[k])
            s.values = [s.values[k] for k in idx]
            s.revisions = [s.revisions[k] for k in idx]
            s.timestamps = [s.timestamps[k] for k in idx]
    return out


def _pytest_benchmark(objs: list[dict]) -> list[dict[str, Any]]:
    rows = []
    for o in objs:
        ci = o.get("commit_info") or {}
        rev = ci.get("id")
        ts = ci.get("time") or o.get("datetime")
        for b in o.get("benchmarks", []):
            st = b.get("stats") or {}
            v = st.get("median", st.get("mean"))
            if v is None:
                continue
            rows.append(
                {
                    "series": b.get("name") or b.get("fullname"),
                    "revision": rev,
                    "timestamp": ts,
                    "value": v,
                    "unit": "s",
                }
            )
    return rows


def load_measurements(
    src: str | Path | bytes, filename: str | None = None, min_points: int = MIN_POINTS
) -> dict[str, SeriesData]:
    """Parse measurements: CSV, JSON array or pytest-benchmark JSON (by extension/content)."""
    text = _read(src)
    name = filename or (str(src) if not isinstance(src, bytes) else "")
    stripped = text.lstrip()
    if name.lower().endswith(".json") or stripped.startswith(("[", "{")):
        try:
            data = json.loads(text)
        except json.JSONDecodeError as e:
            raise IngestError(f"Некоректний JSON: {e.msg} (рядок {e.lineno})") from e
        if isinstance(data, dict) and "benchmarks" in data:
            rows = _pytest_benchmark([data])
        elif (
            isinstance(data, list)
            and data
            and isinstance(data[0], dict)
            and "benchmarks" in data[0]
        ):
            rows = _pytest_benchmark(data)
        elif isinstance(data, list):
            rows = data
        else:
            raise IngestError(
                "JSON має бути масивом об'єктів {series, revision, timestamp, value} "
                "або звітом pytest-benchmark"
            )
    else:
        rows = list(csv.DictReader(io.StringIO(text)))
    series = _rows_to_series(rows, name or "вимірювання")
    short = [s.name for s in series.values() if len(s.values) < min_points]
    if short and len(short) == len(series):
        raise IngestError(f"Ряд «{short[0]}» коротший за {min_points} точок — аналіз неможливий")
    return series


def load_commits(src: str | Path | bytes) -> list[Commit]:
    text = _read(src)
    try:
        data = json.loads(text)
    except json.JSONDecodeError as e:
        raise IngestError(f"commits.json: некоректний JSON ({e.msg}, рядок {e.lineno})") from e
    if isinstance(data, dict) and "commits" in data:
        data = data["commits"]
    if not isinstance(data, list):
        raise IngestError("commits.json має бути масивом об'єктів комітів")
    out = []
    for i, d in enumerate(data):
        if not isinstance(d, dict) or not d.get("hash"):
            raise IngestError(f"commits.json, елемент {i}: відсутнє поле `hash`")
        files = d.get("files") or []
        if not isinstance(files, list):
            raise IngestError(
                f"commits.json, коміт {d['hash'][:10]}: поле `files` має бути масивом"
            )
        out.append(
            Commit(
                hash=str(d["hash"]),
                timestamp=parse_ts(d.get("timestamp")),
                revision=d.get("revision"),
                author=d.get("author") or "",
                message=d.get("message") or "",
                files=[str(f) for f in files],
                lines_added=int(d.get("lines_added") or 0),
                lines_deleted=int(d.get("lines_deleted") or 0),
                added_lines_text=d.get("added_lines_text") or d.get("added_text"),
                repo=d.get("repo"),
            )
        )
    return out


def load_components(src: str | Path | bytes) -> dict[str, list[str]]:
    try:
        data = yaml.safe_load(_read(src)) or {}
    except yaml.YAMLError as e:
        raise IngestError(f"components.yaml: некоректний YAML ({e})") from e
    if not isinstance(data, dict):
        raise IngestError("components.yaml має містити словник «тест: [префікси шляхів]»")
    out = {}
    for k, v in data.items():
        if isinstance(v, str):
            v = [v]
        if not isinstance(v, list):
            raise IngestError(f"components.yaml: для «{k}» очікується список префіксів")
        out[str(k)] = [str(p) for p in v]
    return out
