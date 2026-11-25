"""Pydantic configuration models. Defaults mirror config/default.yaml."""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any, Literal

import yaml
from pydantic import BaseModel, Field, field_validator

PROJECT_ROOT = Path(__file__).resolve().parents[2]
DEFAULT_CONFIG_PATH = PROJECT_ROOT / "config" / "default.yaml"


def data_dir() -> Path:
    return Path(os.environ.get("PERFRADAR_DATA", PROJECT_ROOT / "data"))


def default_db_path() -> Path:
    return Path(os.environ.get("PERFRADAR_DB", data_dir() / "perfradar.db"))


class DetectorConfig(BaseModel):
    window: int = Field(40, ge=3)
    min_history: int = Field(20, ge=3)
    k: float = Field(0.5, ge=0)
    h0: float = Field(4.0, gt=0)
    lam: float = Field(20.0, ge=0)
    z_clip: float = Field(6.0, gt=0)
    n_confirm: int = Field(4, ge=1)
    alpha: float = Field(0.05, gt=0, lt=1)
    delta_min: float = Field(0.02, ge=0)
    delta_noise_mult: float = Field(3.0, ge=0)
    two_sided: bool = False
    adaptive: bool = True
    # --- improvements (IMPROVEMENT_PLAN.md); defaults = method of the plan -----------------
    variant: str = "plan"  # label only: "plan" | "improved"
    noise_est: Literal["mad", "mad_diff"] = "mad"  # V4: MAD of levels or of first differences
    rearm_min: int = Field(0, ge=0)  # V5: after an alert resume only with >= this many base pts
    noise_carry: bool = False  # V5: keep the pre-alert noise as a floor until the base is full
    confirm_noise_mult: float = Field(0.0, ge=0)  # V3: n_confirm grows with relative noise
    n_confirm_max: int = Field(12, ge=1)  # V3: cap for the noise-adaptive n_confirm

    @field_validator("min_history")
    @classmethod
    def _check_hist(cls, v: int, info: Any) -> int:
        w = info.data.get("window")
        if w is not None and v > w:
            raise ValueError("min_history must be <= window")
        return v


DEFAULT_PATTERNS: dict[str, list[str]] = {
    "loops": [r"\bfor\b", r"\bwhile\b", r"\.forEach\b", r"\bmap\("],
    "alloc": [
        r"\bnew\s",
        r"\bmalloc\b",
        r"\bcopy\b",
        r"\bclone\b",
        r"\bappend\b",
        r"\bpush_back\b",
        r"\bconcat\b",
    ],
    "sync": [r"\block\b", r"\bmutex\b", r"\bsynchronized\b", r"\bawait\b", r"\bsleep\b"],
    "io": [r"\bopen\(", r"\bread\b", r"\bwrite\b", r"\bfetch\b", r"\bquery\b"],
    "regex_sort": [r"re\.compile", r"\bsort"],
}


class RankerConfig(BaseModel):
    weights: dict[str, float] = Field(
        default_factory=lambda: {"T": 0.40, "F": 0.25, "H": 0.15, "D": 0.20}
    )
    delta_before: int = Field(2, ge=0)
    theta: float = Field(2.0, gt=0)
    neutral_f: float = Field(0.5, ge=0, le=1)
    risky_patterns: dict[str, list[str]] = Field(default_factory=lambda: dict(DEFAULT_PATTERNS))


class MetricsConfig(BaseModel):
    margin: int = Field(5, ge=0)


class Config(BaseModel):
    detector: DetectorConfig = Field(default_factory=DetectorConfig)
    ranker: RankerConfig = Field(default_factory=RankerConfig)
    metrics: MetricsConfig = Field(default_factory=MetricsConfig)


def _deep_merge(base: dict, over: dict) -> dict:
    out = dict(base)
    for k, v in over.items():
        if isinstance(v, dict) and isinstance(out.get(k), dict) and k != "weights":
            out[k] = _deep_merge(out[k], v)
        else:
            out[k] = v
    return out


def load_config(path: str | Path | None = None, overrides: dict | None = None) -> Config:
    """Load default.yaml, then optional user file, then dict overrides."""
    data: dict = {}
    if DEFAULT_CONFIG_PATH.exists():
        data = yaml.safe_load(DEFAULT_CONFIG_PATH.read_text(encoding="utf-8")) or {}
    if path:
        user = yaml.safe_load(Path(path).read_text(encoding="utf-8")) or {}
        data = _deep_merge(data, user)
    if overrides:
        data = _deep_merge(data, overrides)
    return Config.model_validate(data)
