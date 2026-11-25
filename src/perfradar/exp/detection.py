"""Detection experiments E1-E3 (plan §10).

E1: proposed method vs baselines on the 174 annotated Mozilla series; 50/50 split by series
    (seed 42); every method's parameters are tuned on the training half only (micro-F1), then
    evaluated once on the test half.
E2: sensitivity to regression size and noise on synthetic data.
E3: adaptive vs fixed CUSUM threshold (both tuned on the training half).

All methods are run two-sided on Mozilla data because annotators marked changes in both
directions (regressions and improvements).
"""

from __future__ import annotations

import itertools
import json
import logging
import math
import os
import sqlite3
import time
from collections.abc import Callable
from concurrent.futures import ProcessPoolExecutor
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import numpy as np

from perfradar.config import PROJECT_ROOT, DetectorConfig
from perfradar.core import detector as cusum
from perfradar.core.baselines import edivisive, pelt, perfherder, threshold
from perfradar.core.metrics import consensus_points, evaluate_detection, match_alerts, tcpd_f1
from perfradar.ingest import mozilla, synthetic
from perfradar.models import Alert
from perfradar.storage import repo

log = logging.getLogger(__name__)

RESULTS_DIR = PROJECT_ROOT / "experiments" / "results"
MARGIN = 5


@dataclass
class Item:
    sid: str
    x: np.ndarray
    higher_is_worse: bool
    annotations: dict[str, list[int]]
    truth: list[int]


# ------------------------------------------------------------------ methods


def _cusum(x, hiw, **p) -> list[Alert]:
    cfg = DetectorConfig(**p)
    return cusum.RobustCusumDetector(cfg, higher_is_worse=hiw).detect(x)


def _grid(d: dict[str, list]) -> list[dict[str, Any]]:
    keys = list(d)
    return [dict(zip(keys, vals, strict=True)) for vals in itertools.product(*d.values())]


def _cusum_grid(adaptive: bool) -> list[dict[str, Any]]:
    out = []
    # same h0 range for both variants; with lam > 0 the effective threshold is h0*(1+lam*noise)
    h0s = [3.0, 4.0, 6.0, 8.0, 12.0, 16.0] if adaptive else [4.0, 6.0, 8.0, 12.0, 16.0, 24.0]
    lams = [2.5, 5.0, 10.0, 20.0] if adaptive else [0.0]
    for w, h0, lam, dm, k, nc in itertools.product(
        [20, 40, 60], h0s, lams, [2.0, 3.0, 4.0], [0.5, 1.0], [4, 6]
    ):
        out.append(
            dict(
                window=w,
                min_history=w // 2,
                h0=h0,
                lam=lam,
                delta_noise_mult=dm,
                k=k,
                n_confirm=nc,
                adaptive=adaptive,
                two_sided=True,
            )
        )
    return out


@dataclass
class Method:
    name: str
    label: str
    fn: Callable[..., list[Alert]]
    grid: list[dict[str, Any]]
    mode: str  # "online" | "offline"
    default: dict[str, Any]


def methods() -> dict[str, Method]:
    m = {
        "robust_cusum": Method(
            "robust_cusum",
            "Робастний CUSUM (запропонований)",
            _cusum,
            _cusum_grid(True),
            "online",
            {"two_sided": True},
        ),
        "cusum_fixed": Method(
            "cusum_fixed",
            "CUSUM з фіксованим порогом",
            _cusum,
            _cusum_grid(False),
            "online",
            {"two_sided": True, "adaptive": False},
        ),
        "threshold": Method(
            "threshold",
            "Порогове правило",
            lambda x, hiw, **p: threshold.detect(x, hiw, **p),
            _grid({"window": [10, 20, 40], "rel_threshold": [0.02, 0.05, 0.1, 0.2, 0.4]}),
            "online",
            {},
        ),
        "perfherder": Method(
            "perfherder",
            "t-тест Perfherder",
            lambda x, hiw, **p: perfherder.detect(x, hiw, two_sided=True, **p),
            _grid(perfherder.GRID),
            "online",
            {},
        ),
        "pelt": Method(
            "pelt",
            "PELT (онлайн на префіксах)",
            lambda x, hiw, **p: pelt.detect(x, hiw, two_sided=True, online=True, step=5, **p),
            _grid(pelt.GRID),
            "online",
            {},
        ),
        "pelt_offline": Method(
            "pelt_offline",
            "PELT (офлайн)",
            lambda x, hiw, **p: pelt.detect(x, hiw, two_sided=True, online=False, **p),
            _grid(pelt.GRID),
            "offline",
            {},
        ),
    }
    if edivisive.available():
        m["edivisive"] = Method(
            "edivisive",
            "E-Divisive (офлайн)",
            lambda x, hiw, **p: edivisive.detect(x, hiw, two_sided=True, **p),
            _grid(edivisive.GRID),
            "offline",
            {},
        )
    return m


# ------------------------------------------------------------------ data


def load_annotated(conn: sqlite3.Connection) -> list[Item]:
    items = []
    for sid in repo.series_ids(conn, "mozilla"):
        s = repo.get_series(conn, sid)
        if not s or not s.meta.get("annotated"):
            continue
        x = np.array([m.value for m in repo.get_measurements(conn, sid)], dtype=float)
        ann = mozilla.mean_annotations(conn, sid)
        items.append(Item(sid, x, s.higher_is_worse, ann, consensus_points(ann)))
    return items


def split(items: list[Item], ratio: float = 0.5, seed: int = 42) -> tuple[list[Item], list[Item]]:
    rng = np.random.default_rng(seed)
    idx = rng.permutation(len(items))
    k = int(round(len(items) * ratio))
    train = [items[i] for i in sorted(idx[:k])]
    test = [items[i] for i in sorted(idx[k:])]
    return train, test


# ------------------------------------------------------------------ evaluation


_WORKER_ITEMS: list[Item] = []


def _init_worker(items: list[Item]) -> None:
    global _WORKER_ITEMS
    _WORKER_ITEMS = items


def _alerts_job(args: tuple[str, int, dict, int]) -> tuple[int, int, list[tuple[int, int]]]:
    name, pi, params, ii = args
    it = _WORKER_ITEMS[ii]
    alerts = methods()[name].fn(it.x, it.higher_is_worse, **params)
    return pi, ii, [(a.tau, a.t_alarm) for a in alerts]


def _score(items: list[Item], alerts: list[list[tuple[int, int]]], seconds: float) -> dict:
    rows, tcpd = [], []
    for it, al in zip(items, alerts, strict=True):
        rows.append(([t for _, t in al], it.truth, len(it.x)))
        tcpd.append(tcpd_f1(it.annotations, [tau for tau, _ in al], MARGIN)["f1"])
    res = evaluate_detection(rows, MARGIN)
    out = dict(res["micro"])
    out.update({f"macro_{k}": v for k, v in res["macro"].items()})
    out["tcpd_f1"] = float(np.mean(tcpd)) if tcpd else 0.0
    out["seconds"] = seconds
    return out


def collect_alerts(
    method: Method, grid: list[dict], items: list[Item], workers: int | None = None
) -> tuple[list[list[list[tuple[int, int]]]], float]:
    """(tau, t_alarm) per config per series; parallel over (config, series) pairs."""
    workers = workers or max(1, (os.cpu_count() or 2) - 2)
    jobs = [(method.name, pi, p, ii) for pi, p in enumerate(grid) for ii in range(len(items))]
    found: list[list] = [[None] * len(items) for _ in range(len(grid))]
    t0 = time.perf_counter()
    if workers == 1 or len(jobs) < 4:
        _init_worker(items)
        for pi, ii, al in map(_alerts_job, jobs):
            found[pi][ii] = al
    else:
        with ProcessPoolExecutor(workers, initializer=_init_worker, initargs=(items,)) as ex:
            for pi, ii, al in ex.map(_alerts_job, jobs, chunksize=4):
                found[pi][ii] = al
    per_cfg = (time.perf_counter() - t0) * workers / max(1, len(grid))
    return found, per_cfg


def run_grid(
    method: Method, grid: list[dict], items: list[Item], workers: int | None = None
) -> list[dict]:
    """Evaluate every config of ``grid`` on ``items``."""
    found, per_cfg = collect_alerts(method, grid, items, workers)
    return [_score(items, found[pi], per_cfg) for pi in range(len(grid))]


def evaluate(method: Method, params: dict[str, Any], items: list[Item]) -> dict[str, Any]:
    return run_grid(method, [params], items)[0]


def tune(method: Method, train: list[Item], workers: int | None = None) -> tuple[dict, list[dict]]:
    grid = method.grid or [{}]
    results = run_grid(method, grid, train, workers)
    table = [
        {**p, **{f"train_{k}": v for k, v in r.items()}} for p, r in zip(grid, results, strict=True)
    ]
    best = max(range(len(grid)), key=lambda i: (results[i]["f1"], -results[i]["fp"]))
    return grid[best], table


def run_e1(
    conn: sqlite3.Connection,
    seed: int = 42,
    ratio: float = 0.5,
    method_names: list[str] | None = None,
    out_dir: Path = RESULTS_DIR,
    progress: Callable[[str], None] | None = None,
) -> dict[str, Any]:
    out_dir.mkdir(parents=True, exist_ok=True)
    items = load_annotated(conn)
    if not items:
        raise RuntimeError("no annotated Mozilla series in DB: run `perfradar ingest mozilla`")
    train, test = split(items, ratio, seed)
    all_m = methods()
    names = method_names or list(all_m)
    rows = []
    tuned: dict[str, dict] = {}
    for name in names:
        m = all_m[name]
        if progress:
            progress(f"{name}: tuning {len(m.grid)} configs on {len(train)} series")
        t0 = time.perf_counter()
        best, table = tune(m, train)
        _write_csv(out_dir / f"e1_tuning_{name}.csv", table)
        res = evaluate(m, best, test)
        tuned[name] = best
        rows.append({"method": name, "label": m.label, "mode": m.mode, **res, "params": best})
        log.info("%s done in %.0fs: test F1=%.3f", name, time.perf_counter() - t0, res["f1"])
    prev_path = out_dir / "e1_detection.json"
    if method_names and prev_path.exists():
        prev = json.loads(prev_path.read_text())
        same_split = (
            prev.get("meta", {}).get("seed") == seed and prev.get("meta", {}).get("split") == ratio
        )
        if same_split:
            done = {r["method"] for r in rows}
            order = list(all_m)
            rows = [r for r in prev["rows"] if r["method"] not in done] + rows
            rows.sort(key=lambda r: order.index(r["method"]) if r["method"] in order else 99)
            prev_tuned = (
                json.loads((out_dir / "tuned_params.json").read_text())
                if (out_dir / "tuned_params.json").exists()
                else {}
            )
            tuned = {**prev_tuned, **tuned}
    meta = {
        "experiment": "E1",
        "created_at": datetime.now(UTC).isoformat(),
        "seed": seed,
        "split": ratio,
        "n_train": len(train),
        "n_test": len(test),
        "margin": MARGIN,
        "truth": "точки, з якими згодні ≥ ⌈n/2⌉ анотаторів у межах ±2 (зміни рівня)",
        "train_series": [i.sid for i in train],
        "test_series": [i.sid for i in test],
        "truth_points_test": sum(len(i.truth) for i in test),
    }
    (out_dir / "e1_detection.json").write_text(
        json.dumps({"meta": meta, "rows": rows}, indent=1, default=_json_default)
    )
    _write_csv(
        out_dir / "table1_detection.csv", [{**r, "params": json.dumps(r["params"])} for r in rows]
    )
    (out_dir / "table1_detection.md").write_text(table1_markdown(rows, meta))
    (out_dir / "tuned_params.json").write_text(json.dumps(tuned, indent=1))
    e3 = [r for r in rows if r["method"] in ("robust_cusum", "cusum_fixed")]
    if len(e3) == 2:
        (out_dir / "e3_adaptive.md").write_text(e3_markdown(e3, meta))
    _update_summary(
        out_dir,
        {"e1": {"meta": {k: v for k, v in meta.items() if "series" not in k}, "rows": rows}},
    )
    return {"meta": meta, "rows": rows}


# ------------------------------------------------------------------ E2


def run_e2(
    seed: int = 42,
    reps: int = 50,
    config: DetectorConfig | None = None,
    out_dir: Path = RESULTS_DIR,
    tag: str = "",
) -> list[dict[str, Any]]:
    """Synthetic sensitivity: F1 and delay vs regression size for noise 1/3/5 %."""
    out_dir.mkdir(parents=True, exist_ok=True)
    cfg = config or DetectorConfig()
    grid = synthetic.sensitivity_grid(seed=seed, reps=reps)
    cells: dict[tuple[float, float], list] = {}
    for s in grid:
        a = cusum.RobustCusumDetector(cfg).detect(s.values)
        c = match_alerts([x.t_alarm for x in a], s.change_points, MARGIN, len(s.values))
        # detection within a long window, to report delay also when > MARGIN
        late = [
            x.t_alarm - s.change_points[0] for x in a if 0 <= x.t_alarm - s.change_points[0] <= 50
        ]
        cells.setdefault((s.params["noise"], s.params["shift"]), []).append((c, late))
    rows = []
    for (noise, shift), cs in sorted(cells.items()):
        tp = sum(c.tp for c, _ in cs)
        fp = sum(c.fp for c, _ in cs)
        fn = sum(c.fn for c, _ in cs)
        p = tp / (tp + fp) if tp + fp else 0.0
        r = tp / (tp + fn) if tp + fn else 0.0
        f1 = 2 * p * r / (p + r) if p + r else 0.0
        delays = [d for c, _ in cs for d in c.delays]
        any_delays = [min(lt) for _, lt in cs if lt]
        rows.append(
            {
                "noise": noise,
                "shift": shift,
                "f1": f1,
                "precision": p,
                "recall": r,
                "delay_median": float(np.median(delays)) if delays else math.nan,
                "detected_within_50": len(any_delays) / len(cs),
                "delay_median_within_50": float(np.median(any_delays)) if any_delays else math.nan,
                "n": len(cs),
            }
        )
    name = f"e2_sensitivity{tag}"
    _write_csv(out_dir / f"{name}.csv", rows)
    _plot_e2(rows, out_dir, tag)
    (out_dir / f"{name}.md").write_text(e2_markdown(rows, cfg))
    _update_summary(out_dir, {f"e2{tag}": {"rows": rows, "params": cfg.model_dump()}})
    return rows


def _plot_e2(rows: list[dict], out_dir: Path, tag: str = "") -> None:
    import matplotlib

    matplotlib.use("Agg")
    import matplotlib.pyplot as plt

    fig, axes = plt.subplots(1, 2, figsize=(10, 4))
    for noise in sorted({r["noise"] for r in rows}):
        rs = [r for r in rows if r["noise"] == noise]
        xs = [100 * r["shift"] for r in rs]
        axes[0].plot(xs, [r["f1"] for r in rs], marker="o", label=f"σ = {100 * noise:.0f} %")
        axes[1].plot(
            xs,
            [r["delay_median_within_50"] for r in rs],
            marker="o",
            label=f"σ = {100 * noise:.0f} %",
        )
    axes[0].set_xlabel("Величина регресії, %")
    axes[0].set_ylabel("F1 (M = 5)")
    axes[0].set_ylim(0, 1.05)
    axes[1].set_xlabel("Величина регресії, %")
    axes[1].set_ylabel("Медіанна затримка, точок")
    for ax in axes:
        ax.grid(alpha=0.3)
        ax.legend()
    fig.tight_layout()
    fig.savefig(out_dir / f"e2_sensitivity{tag}.png", dpi=150)
    plt.close(fig)


# ------------------------------------------------------------------ output helpers


def _json_default(o):
    if isinstance(o, float | np.floating) and (math.isnan(o) or math.isinf(o)):
        return None
    if isinstance(o, np.integer):
        return int(o)
    if isinstance(o, np.floating):
        return float(o)
    return str(o)


def _write_csv(path: Path, rows: list[dict]) -> None:
    import csv

    if not rows:
        path.write_text("")
        return
    keys: list[str] = []
    for r in rows:
        for k in r:
            if k not in keys:
                keys.append(k)
    with path.open("w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=keys)
        w.writeheader()
        for r in rows:
            w.writerow({k: r.get(k) for k in keys})


def _fmt(v: float, digits: int = 3) -> str:
    if v is None or (isinstance(v, float) and math.isnan(v)):
        return "—"
    return f"{v:.{digits}f}"


def table1_markdown(rows: list[dict], meta: dict) -> str:
    lines = [
        "**Таблиця 1.** Виявлення точок зміни на тестовій частині 174 розмічених рядів Mozilla "
        f"({meta['n_test']} рядів, {meta['truth_points_test']} еталонних точок; допуск M = "
        f"{meta['margin']}; параметри підібрано на {meta['n_train']} навчальних рядах, seed "
        f"{meta['seed']}).",
        "",
        "| Метод | Режим | Precision | Recall | F1 | Медіанна затримка | FP / 1000 точок | "
        "F1 (TCPDBench) |",
        "|---|---|---|---|---|---|---|---|",
    ]
    for r in rows:
        lines.append(
            f"| {r['label']} | {'онлайн' if r['mode'] == 'online' else 'офлайн'} | "
            f"{_fmt(r['precision'])} | {_fmt(r['recall'])} | **{_fmt(r['f1'])}** | "
            f"{_fmt(r['delay_median'], 1)} | {_fmt(r['fp_per_1000'], 2)} | {_fmt(r['tcpd_f1'])} |"
        )
    lines += [
        "",
        "Примітки: TP — сповіщення в межах [c, c + M] після еталонної точки c; для офлайн-методів "
        "момент сповіщення дорівнює знайденій точці (нульова затримка — вони бачать увесь ряд). "
        "F1 (TCPDBench) — середнє по рядах, симетричний допуск ±M, усереднення по анотаторах.",
    ]
    return "\n".join(lines) + "\n"


def e3_markdown(rows: list[dict], meta: dict) -> str:
    lines = [
        "**Таблиця E3.** Вплив адаптивного порогу h_t = h0·(1 + λ·noise) порівняно з фіксованим "
        f"порогом (тестова частина, {meta['n_test']} рядів; обидва варіанти налаштовано на "
        "навчальній частині).",
        "",
        "| Варіант | Precision | Recall | F1 | Медіанна затримка | FP / 1000 | Параметри |",
        "|---|---|---|---|---|---|---|",
    ]
    for r in rows:
        p = r["params"]
        ps = f"W={p['window']}, h0={p['h0']}, λ={p['lam']}, k={p['k']}, δ×{p['delta_noise_mult']}"
        lines.append(
            f"| {r['label']} | {_fmt(r['precision'])} | {_fmt(r['recall'])} | {_fmt(r['f1'])} | "
            f"{_fmt(r['delay_median'], 1)} | {_fmt(r['fp_per_1000'], 2)} | {ps} |"
        )
    return "\n".join(lines) + "\n"


def e2_markdown(rows: list[dict], cfg: DetectorConfig) -> str:
    lines = [
        "**E2.** Чутливість робастного CUSUM до величини регресії та рівня шуму (синтетичні ряди, "
        "300 точок, один зсув у точці 150, 50 повторів на клітинку; параметри за замовчуванням).",
        "",
        "| Шум σ | Зсув | F1 (M = 5) | Recall | Виявлено ≤ 50 точок | Медіанна затримка |",
        "|---|---|---|---|---|---|",
    ]
    for r in rows:
        lines.append(
            f"| {100 * r['noise']:.0f} % | {100 * r['shift']:.1f} % | {_fmt(r['f1'])} | "
            f"{_fmt(r['recall'])} | {_fmt(r['detected_within_50'], 2)} | "
            f"{_fmt(r['delay_median_within_50'], 1)} |"
        )
    return "\n".join(lines) + "\n"


def _update_summary(out_dir: Path, patch: dict) -> None:
    path = out_dir / "summary.json"
    data = json.loads(path.read_text()) if path.exists() else {}
    data.update(json.loads(json.dumps(patch, default=_json_default)))
    data["updated_at"] = datetime.now(UTC).isoformat()
    path.write_text(json.dumps(data, indent=1, default=_json_default))
