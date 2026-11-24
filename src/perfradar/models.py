"""Domain objects shared by all layers."""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from datetime import datetime
from typing import Any


@dataclass
class Series:
    """One performance test on one platform."""

    id: str
    name: str
    source: str = "upload"  # "mozilla" | "upload" | "synthetic" | "ci"
    unit: str | None = None
    higher_is_worse: bool = True
    component: str | None = None
    meta: dict[str, Any] = field(default_factory=dict)


@dataclass
class Measurement:
    series_id: str
    idx: int
    revision: str | None
    timestamp: datetime | None
    value: float


@dataclass
class Alert:
    series_id: str
    tau: int  # estimated change point (index)
    t_alarm: int  # index at which the alert is raised
    effect: float  # relative degradation, 0.047 = +4.7 %
    p_value: float
    method: str = "robust_cusum"

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class Commit:
    hash: str
    timestamp: datetime | None = None
    revision: str | None = None
    author: str = ""
    message: str = ""
    files: list[str] = field(default_factory=list)
    lines_added: int = 0
    lines_deleted: int = 0
    added_lines_text: str | None = None
    repo: str | None = None

    def to_dict(self) -> dict[str, Any]:
        d = asdict(self)
        d["timestamp"] = self.timestamp.isoformat() if self.timestamp else None
        return d


@dataclass
class RankedCommit:
    commit: Commit
    score: float
    components: dict[str, float]
    rank: int

    def to_dict(self) -> dict[str, Any]:
        d = self.commit.to_dict()
        d.pop("added_lines_text", None)
        return {"rank": self.rank, "score": self.score, "components": self.components, "commit": d}


@dataclass
class Run:
    id: str
    created_at: datetime
    kind: str  # "analyze" | "experiment"
    params: dict[str, Any]
    input_name: str | None = None
    status: str = "done"
