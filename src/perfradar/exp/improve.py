"""Detector-improvement experiments (IMPROVEMENT_PLAN.md, steps X0-X5).

Protocol:
  * only the E1 *training* half (87 series) is used for development;
  * every variant is assessed by inner cross-validation: 2 repeats x 2 folds over training
    series — choose the best config on fold A (micro-F1, ties -> fewer FP), score it on fold B;
  * the E1 *test* half is used once, at the end (``run_final``), for the pre-declared methods:
    the best single-detector variant, the V8 vote ensemble, the plan detector and Perfherder;
    95 % bootstrap CIs over series and paired differences are reported.

Variants (approved: V3, V4, V5; V1/V8 need no formula change):
  V1  random search over the plan detector's parameters
  V4  noise scale from MAD of first differences
  V5  anti-cascade: resume after an alert only with >= rearm_min base points, noise floor
  V3  n_confirm grows with relative noise
  V8  vote: CUSUM alert confirmed by a Perfherder alert within ``tol`` points
"""

from __future__ import annotations

import json
import logging
import math
import time
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import numpy as np

from perfradar.core.metrics import DetectionCounts, match_alerts, tcpd_f1
from perfradar.exp.detection import (
    RESULTS_DIR,
    Item,
    _fmt,
    _json_default,
    _update_summary,
    _write_csv,
    collect_alerts,
    load_annotated,
    methods,
    split,
)

log = logging.getLogger(__name__)

MARGIN = 5
N_CONFIGS = 400
SEARCH_SEED = 7
CV_SEEDS = (101, 202)

BASE_SPACE: dict[str, list] = {
    "window": [20, 30, 40, 60, 80],
    "k": [0.25, 0.5, 0.75, 1.0, 1.5],
    "h0": [2.0, 3.0, 4.0, 6.0, 8.0, 12.0, 16.0, 24.0],
    "lam": [2.5, 5.0, 10.0, 20.0, 40.0],
    "z_clip": [3.0, 4.0, 6.0],
    "n_confirm": [3, 4, 5, 6],
    "alpha": [0.01, 0.05, 0.1],
    "delta_min": [0.01, 0.02, 0.03],
    "delta_noise_mult": [1.0, 1.5, 2.0, 3.0, 4.0],
}

VARIANT_SPACE: dict[str, dict[str, list]] = {
    "V1": {},
    "V4": {"noise_est": ["mad_diff"]},
    "V5": {"rearm_min": [20, 30, 40, 60], "noise_carry": [True, False]},
    "V3": {"confirm_noise_mult": [5.0, 10.0, 20.0, 40.0], "n_confirm_max": [6, 8, 10]},
    "V4+V5": {
        "noise_est": ["mad_diff"],
        "rearm_min": [20, 30, 40, 60],
        "noise_carry": [True, False],
    },
    "V3+V4": {
        "noise_est": ["mad_diff"],
        "confirm_noise_mult": [5.0, 10.0, 20.0, 40.0],
        "n_confirm_max": [6, 8, 10],
    },
    "V3+V4+V5": {
        "noise_est": ["mad_diff"],
        "rearm_min": [20, 30, 40, 60],
        "noise_carry": [True, False],
        "confirm_noise_mult": [5.0, 10.0, 20.0, 40.0],
        "n_confirm_max": [6, 8, 10],
    },
}

LABELS = {
    "plan": "Робастний CUSUM (метод плану, сітка E1)",
    "V1": "V1: випадковий пошук параметрів",
    "V4": "V4: шум за MAD різниць",
    "V5": "V5: захист від каскаду",
    "V3": "V3: підтвердження залежить від шуму",
    "V4+V5": "V4 + V5",
    "V3+V4": "V3 + V4",
    "V3+V4+V5": "V3 + V4 + V5",
    "V8": "V8: голосування CUSUM + Perfherder",
    "perfherder": "t-тест Perfherder",
}


# ------------------------------------------------------------------ configs


def sample_configs(variant: str, n: int = N_CONFIGS, seed: int = SEARCH_SEED) -> list[dict]:
    """Same base parameter draws for every variant (common random numbers), plus the variant's
    own options drawn from an independent stream."""
    rng_base = np.random.default_rng(seed)
    rng_var = np.random.default_rng(seed + 1000)
    out = []
    for _ in range(n):
        c = {k: v[int(rng_base.integers(len(v)))] for k, v in BASE_SPACE.items()}
        c = {k: (v.item() if hasattr(v, "item") else v) for k, v in c.items()}
        c["min_history"] = max(5, c["window"] // 2)
        c.update(adaptive=True, two_sided=True)
        for k, v in VARIANT_SPACE[variant].items():
            val = v[int(rng_var.integers(len(v)))]
            c[k] = val.item() if hasattr(val, "item") else val
        if variant != "V1":
            c["variant"] = variant
        out.append(c)
    return out


# ------------------------------------------------------------------ scoring


def counts_table(
    items: list[Item], alerts: list[list[list[tuple[int, int]]]], margin: int = MARGIN
) -> list[list[DetectionCounts]]:
    """counts[config][series] for fast aggregation over arbitrary series subsets."""
    return [
        [
            match_alerts([t for _, t in al], it.truth, margin, len(it.x))
            for it, al in zip(items, cfg_alerts, strict=True)
        ]
        for cfg_alerts in alerts
    ]


def aggregate(counts: list[DetectionCounts], idx: list[int] | None = None) -> dict[str, float]:
    tot = DetectionCounts()
    for i in idx if idx is not None else range(len(counts)):
        tot += counts[i]
    return tot.summary()


def _best(table: list[list[DetectionCounts]], idx: list[int]) -> int:
    scores = [aggregate(row, idx) for row in table]
    return max(range(len(table)), key=lambda i: (scores[i]["f1"], -scores[i]["fp"]))


def folds(n: int) -> list[tuple[list[int], list[int]]]:
    out = []
    for seed in CV_SEEDS:
        perm = np.random.default_rng(seed).permutation(n)
        a, b = sorted(perm[: n // 2].tolist()), sorted(perm[n // 2 :].tolist())
        out += [(a, b), (b, a)]
    return out


def cross_validate(table: list[list[DetectionCounts]], n_series: int) -> dict[str, Any]:
    res = []
    for a, b in folds(n_series):
        i = _best(table, a)
        r = aggregate(table[i], b)
        r["config_index"] = i
        res.append(r)
    keys = ("f1", "precision", "recall", "fp_per_1000", "delay_median")
    out: dict[str, Any] = {}
    for k in keys:
        vals = [r[k] for r in res if not (isinstance(r[k], float) and math.isnan(r[k]))]
        out[k] = float(np.mean(vals)) if vals else math.nan
        out[k + "_sd"] = float(np.std(vals)) if vals else math.nan
    out["folds"] = res
    return out


# ------------------------------------------------------------------ V8 vote ensemble


def vote(
    cusum: list[tuple[int, int]], ph: list[tuple[int, int]], tol: int
) -> list[tuple[int, int]]:
    """CUSUM alerts confirmed by a Perfherder alert within ``tol`` points (alarm at the later
    of the two moments); each Perfherder alert confirms at most one CUSUM alert."""
    used: set[int] = set()
    out = []
    for tau, t in cusum:
        best = None
        for j, (_, tp) in enumerate(ph):
            if j not in used and abs(tp - t) <= tol and (best is None or abs(tp - t) < best[1]):
                best = (j, abs(tp - t))
        if best is not None:
            used.add(best[0])
            out.append((tau, max(t, ph[best[0]][1])))
    return out


# ------------------------------------------------------------------ main CV experiment


def _cache(out_dir: Path) -> Path:
    return out_dir.parent.parent / "data" / "improve_cache"


def run_cv(
    conn,
    variants: list[str] | None = None,
    n_configs: int = N_CONFIGS,
    out_dir: Path = RESULTS_DIR,
    progress: Callable[[str], None] | None = print,
) -> dict[str, Any]:
    items = load_annotated(conn)
    train, _test = split(items)  # the test half is NOT touched here
    n = len(train)
    m = methods()
    rows: list[dict[str, Any]] = []
    store: dict[str, Any] = {}

    def run(name: str, method_name: str, grid: list[dict]) -> None:
        t0 = time.perf_counter()
        alerts, _ = collect_alerts(m[method_name], grid, train)
        table = counts_table(train, alerts)
        cv = cross_validate(table, n)
        best_all = _best(table, list(range(n)))
        store[name] = {"grid": grid, "alerts": alerts, "table": table, "best": best_all}
        rows.append(
            {
                "variant": name,
                "label": LABELS.get(name, name),
                "n_configs": len(grid),
                **{k: v for k, v in cv.items() if k != "folds"},
                "train_f1_best": aggregate(table[best_all])["f1"],
                "best_params": grid[best_all],
                "seconds": time.perf_counter() - t0,
            }
        )
        if progress:
            progress(
                f"{name}: CV F1 = {cv['f1']:.3f} ± {cv['f1_sd']:.3f} "
                f"({time.perf_counter() - t0:.0f}s)"
            )

    # reference points: the plan detector with its E1 grid, Perfherder with the REALISE grid
    run("plan", "robust_cusum", m["robust_cusum"].grid)
    run("perfherder", "perfherder", m["perfherder"].grid)
    for v in variants or list(VARIANT_SPACE):
        run(v, "robust_cusum", sample_configs(v, n_configs))

    # V8: vote of the best CUSUM variant (by CV) with Perfherder; pairs from the top configs
    cus_names = [r["variant"] for r in rows if r["variant"] not in ("perfherder",)]
    best_cus = max(cus_names, key=lambda v: next(r["f1"] for r in rows if r["variant"] == v))
    ens = _ensemble_table(train, store[best_cus], store["perfherder"])
    cv = cross_validate(ens["table"], n)
    best_all = _best(ens["table"], list(range(n)))
    store["V8"] = {**ens, "best": best_all}
    rows.append(
        {
            "variant": "V8",
            "label": f"{LABELS['V8']} ({best_cus})",
            "n_configs": len(ens["pairs"]),
            **{k: v for k, v in cv.items() if k != "folds"},
            "train_f1_best": aggregate(ens["table"][best_all])["f1"],
            "best_params": ens["pairs"][best_all],
            "seconds": 0.0,
        }
    )
    if progress:
        progress(f"V8 ({best_cus}): CV F1 = {cv['f1']:.3f} ± {cv['f1_sd']:.3f}")

    meta = {
        "experiment": "improvement CV (X1-X3)",
        "created_at": datetime.now(UTC).isoformat(),
        "n_train_series": n,
        "cv": "2 repeats x 2 folds over training series, seeds " + ", ".join(map(str, CV_SEEDS)),
        "n_configs_random_search": n_configs,
        "search_seed": SEARCH_SEED,
        "margin": MARGIN,
        "v8_based_on": best_cus,
    }
    out_dir.mkdir(parents=True, exist_ok=True)
    (out_dir / "improve_cv.json").write_text(
        json.dumps({"meta": meta, "rows": rows}, indent=1, default=_json_default)
    )
    _write_csv(
        out_dir / "improve_cv.csv",
        [
            {
                **{k: v for k, v in r.items() if k != "best_params"},
                "best_params": json.dumps(r["best_params"], default=_json_default),
            }
            for r in rows
        ],
    )
    (out_dir / "improve_cv.md").write_text(cv_markdown(rows, meta))
    _update_summary(out_dir, {"improve_cv": {"meta": meta, "rows": rows}})
    return {"meta": meta, "rows": rows, "store": store}


def _ensemble_table(train: list[Item], cus: dict, ph: dict, top_c: int = 15, top_p: int = 10):
    n = len(train)
    c_scores = [aggregate(row)["f1"] for row in cus["table"]]
    p_scores = [aggregate(row)["f1"] for row in ph["table"]]
    c_idx = sorted(range(len(c_scores)), key=lambda i: -c_scores[i])[:top_c]
    p_idx = sorted(range(len(p_scores)), key=lambda i: -p_scores[i])[:top_p]
    pairs, alerts = [], []
    for ci in c_idx:
        for pi in p_idx:
            for tol in (2, 3, 5):
                pairs.append({"cusum": cus["grid"][ci], "perfherder": ph["grid"][pi], "tol": tol})
                alerts.append(
                    [vote(cus["alerts"][ci][s], ph["alerts"][pi][s], tol) for s in range(n)]
                )
    return {"pairs": pairs, "alerts": alerts, "table": counts_table(train, alerts)}


# ------------------------------------------------------------------ final test (X5)


def bootstrap(counts: list[DetectionCounts], b: int = 2000, seed: int = 42) -> dict[str, float]:
    rng = np.random.default_rng(seed)
    n = len(counts)
    f1 = []
    for _ in range(b):
        idx = rng.integers(0, n, n)
        f1.append(aggregate(counts, idx.tolist())["f1"])
    return {"f1_lo": float(np.percentile(f1, 2.5)), "f1_hi": float(np.percentile(f1, 97.5))}


def paired_diff(
    a: list[DetectionCounts], b: list[DetectionCounts], n_boot: int = 2000, seed: int = 42
) -> dict[str, float]:
    rng = np.random.default_rng(seed)
    n = len(a)
    d = []
    for _ in range(n_boot):
        idx = rng.integers(0, n, n).tolist()
        d.append(aggregate(a, idx)["f1"] - aggregate(b, idx)["f1"])
    d = np.asarray(d)
    return {
        "diff": float(aggregate(a)["f1"] - aggregate(b)["f1"]),
        "lo": float(np.percentile(d, 2.5)),
        "hi": float(np.percentile(d, 97.5)),
        "p_le_0": float((d <= 0).mean()),
    }


def run_final(
    conn,
    cv_result: dict[str, Any] | None = None,
    out_dir: Path = RESULTS_DIR,
    progress: Callable[[str], None] | None = print,
) -> dict[str, Any]:
    """ONE evaluation on the frozen E1 test half for the pre-declared methods."""
    cv_path = out_dir / "improve_cv.json"
    cv_rows = (cv_result or json.loads(cv_path.read_text()))["rows"]
    tuned = json.loads((out_dir / "tuned_params.json").read_text())
    items = load_annotated(conn)
    _train, test = split(items)
    m = methods()
    cus_rows = [r for r in cv_rows if r["variant"] not in ("perfherder", "V8", "plan")]
    best = max(cus_rows, key=lambda r: r["f1"])
    v8 = next(r for r in cv_rows if r["variant"] == "V8")

    def alerts_of(method_name: str, params: dict) -> list[list[tuple[int, int]]]:
        return collect_alerts(m[method_name], [params], test)[0][0]

    runs = {
        "plan": ("robust_cusum", tuned["robust_cusum"]),
        best["variant"]: ("robust_cusum", best["best_params"]),
        "perfherder": ("perfherder", tuned["perfherder"]),
    }
    alerts = {k: alerts_of(*v) for k, v in runs.items()}
    vp = v8["best_params"]
    c_al = alerts_of("robust_cusum", vp["cusum"])
    p_al = alerts_of("perfherder", vp["perfherder"])
    alerts["V8"] = [vote(c_al[s], p_al[s], vp["tol"]) for s in range(len(test))]

    rows = []
    counts5 = {k: counts_table(test, [a])[0] for k, a in alerts.items()}
    for name, al in alerts.items():
        r = {"variant": name, "label": LABELS.get(name, name), **aggregate(counts5[name])}
        r.update(bootstrap(counts5[name]))
        for mm in (3, 10):
            r[f"f1_M{mm}"] = aggregate(counts_table(test, [al], margin=mm)[0])["f1"]
        r["tcpd_f1"] = float(
            np.mean(
                [
                    tcpd_f1(it.annotations, [tau for tau, _ in a], MARGIN)["f1"]
                    for it, a in zip(test, al, strict=True)
                ]
            )
        )
        r["vs_plan"] = paired_diff(counts5[name], counts5["plan"]) if name != "plan" else None
        r["vs_perfherder"] = (
            paired_diff(counts5[name], counts5["perfherder"]) if name != "perfherder" else None
        )
        r["params"] = runs.get(name, (None, vp))[1]
        rows.append(r)
        if progress:
            progress(f"{name}: test F1 = {r['f1']:.3f} [{r['f1_lo']:.3f}, {r['f1_hi']:.3f}]")
    meta = {
        "experiment": "improvement final test (X5)",
        "created_at": datetime.now(UTC).isoformat(),
        "n_test_series": len(test),
        "truth_points": sum(len(i.truth) for i in test),
        "best_variant_by_cv": best["variant"],
        "bootstrap": "2000 resamples of test series, 95 % percentile CI",
    }
    (out_dir / "improve_final.json").write_text(
        json.dumps({"meta": meta, "rows": rows}, indent=1, default=_json_default)
    )
    (out_dir / "improve_final.md").write_text(final_markdown(rows, meta))
    _update_summary(out_dir, {"improve_final": {"meta": meta, "rows": rows}})
    return {"meta": meta, "rows": rows}


# ------------------------------------------------------------------ markdown


def cv_markdown(rows: list[dict], meta: dict) -> str:
    lines = [
        "**Покращення детектора: внутрішня крос-валідація** (лише навчальна половина E1, "
        f"{meta['n_train_series']} рядів; {meta['cv']}; у кожному фолді параметри обираються на "
        "одній половині й оцінюються на іншій; випадковий пошук — "
        f"{meta['n_configs_random_search']} конфігурацій, seed {meta['search_seed']}; M = "
        f"{meta['margin']}).",
        "",
        "| Варіант | Конфігурацій | CV F1 (± sd) | Precision | Recall | FP / 1000 | "
        "Медіанна затримка | F1 на всьому train (найкраща) |",
        "|---|---|---|---|---|---|---|---|",
    ]
    for r in rows:
        lines.append(
            f"| {r['label']} | {r['n_configs']} | **{_fmt(r['f1'])}** ± {_fmt(r['f1_sd'])} | "
            f"{_fmt(r['precision'])} | {_fmt(r['recall'])} | {_fmt(r['fp_per_1000'], 2)} | "
            f"{_fmt(r['delay_median'], 1)} | {_fmt(r['train_f1_best'])} |"
        )
    return "\n".join(lines) + "\n"


def final_markdown(rows: list[dict], meta: dict) -> str:
    lines = [
        "**Покращення детектора: фінальна перевірка на тестовій половині E1** "
        f"({meta['n_test_series']} рядів, {meta['truth_points']} еталонних точок; один запуск; "
        f"найкращий варіант за CV — {meta['best_variant_by_cv']}; 95 % бутстреп-інтервали за "
        "рядами).",
        "",
        "| Метод | Precision | Recall | F1 [95 % CI] | F1 (M=3) | F1 (M=10) | FP / 1000 | "
        "Затримка | Δ F1 vs план [CI] | Δ F1 vs Perfherder [CI] |",
        "|---|---|---|---|---|---|---|---|---|---|",
    ]

    def d(x):
        if not x:
            return "—"
        return f"{x['diff']:+.3f} [{x['lo']:+.3f}, {x['hi']:+.3f}]"

    for r in rows:
        lines.append(
            f"| {r['label']} | {_fmt(r['precision'])} | {_fmt(r['recall'])} | "
            f"**{_fmt(r['f1'])}** [{_fmt(r['f1_lo'])}, {_fmt(r['f1_hi'])}] | "
            f"{_fmt(r['f1_M3'])} | {_fmt(r['f1_M10'])} | {_fmt(r['fp_per_1000'], 2)} | "
            f"{_fmt(r['delay_median'], 1)} | {d(r['vs_plan'])} | {d(r['vs_perfherder'])} |"
        )
    lines += [
        "",
        "Δ F1 — парна різниця з бутстреп-інтервалом; якщо інтервал містить 0, різниця "
        "статистично не значуща.",
    ]
    return "\n".join(lines) + "\n"


# ------------------------------------------------------------------ X4: synthetic regression check


def synthetic_check(params: dict, seed: int = 1) -> dict[str, float]:
    """Plan §11 acceptance checks for a detector config (one-sided, as in production use)."""
    from perfradar.config import DetectorConfig
    from perfradar.core.detector import RobustCusumDetector
    from perfradar.ingest.synthetic import make_series

    p = {k: v for k, v in params.items() if k != "two_sided"}
    cfg = DetectorConfig(**p, two_sided=False)
    rng = np.random.default_rng(seed)
    fa = sum(
        bool(RobustCusumDetector(cfg).detect(make_series(rng, n=300, noise=0.03, outlier_rate=0)))
        for _ in range(200)
    )
    ok = 0
    for _ in range(100):
        x = make_series(rng, n=300, noise=0.02, change_points=[150], shifts=[0.10], outlier_rate=0)
        ok += any(150 <= a.t_alarm <= 155 for a in RobustCusumDetector(cfg).detect(x))
    out_hits = 0
    for _ in range(50):
        x = make_series(rng, n=300, noise=0.02, outlier_rate=0)
        x[120] *= 3.0
        out_hits += bool(RobustCusumDetector(cfg).detect(x))
    return {
        "false_alarm_series_share": fa / 200,
        "detect_10pct_within_5": ok / 100,
        "single_outlier_alarm_share": out_hits / 50,
    }
