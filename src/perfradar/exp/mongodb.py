"""External validation on the MongoDB dataset (DOCS.md §5.9).

M4 "transfer": parameters chosen on Mozilla (E1 / improvement study), NO tuning on MongoDB.
M5 "within": random subsample, 50/50 split by series, tuning on the training half only,
one evaluation on the test half; the transfer configs are evaluated on the same test half.

Ground truth: E-Divisive change points triaged ``true_positive``. Main ("lenient") metric
ignores alarms within ±M of change points nobody triaged (not_triaged / under_investigation);
the "strict" metric counts every unmatched alarm as FP. Alarms near ``false_positive`` points
are always FP. Two-sided detection, M = 5.
"""

from __future__ import annotations

import json
import logging
import math
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import numpy as np

from perfradar.config import data_dir, load_config
from perfradar.core.metrics import DetectionCounts, match_alerts
from perfradar.exp import improve
from perfradar.exp.detection import (
    RESULTS_DIR,
    Item,
    _fmt,
    _json_default,
    _update_summary,
    _write_csv,
    collect_alerts,
    methods,
)
from perfradar.ingest import mongodb

log = logging.getLogger(__name__)
MARGIN = 5
CACHE = "mongodb/selected.json.gz"
ROOT = "mongodb/mongodb_performance_results"


@dataclass
class MItem(Item):
    ignore: list[int] = field(default_factory=list)
    project: str = ""


def load_items() -> tuple[list[MItem], dict]:
    cache = data_dir() / CACHE
    if cache.exists():
        series, stats = mongodb.load_cache(cache)
    else:
        series, stats = mongodb.build(data_dir() / ROOT)
        mongodb.save_cache(cache, series, stats)
    items = [
        MItem(
            sid=s.sid,
            x=np.asarray(s.values, dtype=float),
            higher_is_worse=s.higher_is_worse,
            annotations={},
            truth=s.truth,
            ignore=s.unlabeled,
            project=s.key[0],
        )
        for s in series
    ]
    return items, stats


def match_lenient(
    alarms: list[int], truth: list[int], ignore: list[int], n: int, margin: int = MARGIN
) -> tuple[DetectionCounts, DetectionCounts]:
    """(lenient, strict) counts. Lenient drops unmatched alarms within ±margin of an
    untriaged change point."""
    strict = match_alerts(alarms, truth, margin, n)
    # recompute which alarms were matched (same greedy rule as match_alerts)
    t_sorted = sorted(set(truth))
    used = [False] * len(t_sorted)
    unmatched = []
    for a in sorted(alarms):
        hit = next(
            (i for i, c in enumerate(t_sorted) if not used[i] and c <= a <= c + margin), None
        )
        if hit is None:
            unmatched.append(a)
        else:
            used[hit] = True
    fp = sum(1 for a in unmatched if not any(abs(a - u) <= margin for u in ignore))
    lenient = DetectionCounts(
        tp=strict.tp, fp=fp, fn=strict.fn, n_points=n, delays=list(strict.delays)
    )
    return lenient, strict


def counts_for(
    items: list[MItem], alerts: list[list[tuple[int, int]]]
) -> tuple[list[DetectionCounts], list[DetectionCounts]]:
    len_, str_ = [], []
    for it, al in zip(items, alerts, strict=True):
        a, b = match_lenient([t for _, t in al], it.truth, it.ignore, len(it.x))
        len_.append(a)
        str_.append(b)
    return len_, str_


def transfer_configs() -> dict[str, tuple[str, dict]]:
    res = RESULTS_DIR
    tuned = json.loads((res / "tuned_params.json").read_text())
    improved = load_config(Path(__file__).resolve().parents[3] / "config" / "variant_improved.yaml")
    imp = improved.detector.model_dump()
    imp["two_sided"] = True
    cfgs = {
        "robust_cusum": ("robust_cusum", tuned["robust_cusum"]),
        "improved_v4": ("robust_cusum", imp),
        "cusum_fixed": ("cusum_fixed", tuned["cusum_fixed"]),
        "threshold": ("threshold", tuned["threshold"]),
        "perfherder": ("perfherder", tuned["perfherder"]),
        "pelt_offline": ("pelt_offline", tuned["pelt_offline"]),
    }
    if "edivisive" in tuned:
        cfgs["edivisive"] = ("edivisive", tuned["edivisive"])
    return cfgs


LABELS = {
    "robust_cusum": "Робастний CUSUM (базовий режим)",
    "improved_v4": "Покращений режим V4",
    "cusum_fixed": "CUSUM з фіксованим порогом",
    "threshold": "Порогове правило",
    "perfherder": "t-тест Perfherder",
    "pelt_offline": "PELT (офлайн)",
    "edivisive": "E-Divisive (офлайн; генерує кандидатів для еталону)",
    "v8": "V8: голосування V4 + Perfherder",
}


def _row(name: str, len_c, str_c, extra: dict | None = None) -> dict[str, Any]:
    lm = improve.aggregate(len_c)
    sm = improve.aggregate(str_c)
    ci = improve.bootstrap(len_c)
    return {
        "method": name,
        "label": LABELS.get(name, name),
        **{k: lm[k] for k in ("precision", "recall", "f1", "fp_per_1000", "delay_median")},
        "f1_lo": ci["f1_lo"],
        "f1_hi": ci["f1_hi"],
        "strict_precision": sm["precision"],
        "strict_f1": sm["f1"],
        **(extra or {}),
    }


def run_transfer(
    max_edivisive: int = 500, seed: int = 42, out_dir: Path = RESULTS_DIR, progress=print
) -> dict[str, Any]:
    items, stats = load_items()
    m = methods()
    rows, alerts_by = [], {}
    for name, (mname, params) in transfer_configs().items():
        sub = items
        if name == "edivisive" and len(items) > max_edivisive:
            idx = sorted(np.random.default_rng(seed).choice(len(items), max_edivisive, False))
            sub = [items[i] for i in idx]
        al = collect_alerts(m[mname], [params], sub)[0][0]
        alerts_by[name] = (sub, al)
        lc, sc = counts_for(sub, al)
        rows.append(_row(name, lc, sc, {"n_series": len(sub)}))
        if progress:
            progress(f"{name}: F1 {rows[-1]['f1']:.3f} (n={len(sub)})")
    # V8 vote: improved V4 + Perfherder, tolerance from the improvement study
    fin = json.loads((out_dir / "improve_final.json").read_text())
    tol = next(r for r in fin["rows"] if r["variant"] == "V8")["params"]["tol"]
    v4 = alerts_by["improved_v4"][1]
    ph = alerts_by["perfherder"][1]
    al = [improve.vote(v4[i], ph[i], tol) for i in range(len(items))]
    lc, sc = counts_for(items, al)
    rows.append(_row("v8", lc, sc, {"n_series": len(items)}))
    # paired differences vs plan CUSUM and Perfherder (lenient, full set)
    base = {n: counts_for(items, alerts_by[n][1])[0] for n in ("robust_cusum", "perfherder")}
    base_v8 = lc
    for r in rows:
        if r["n_series"] != len(items):
            continue
        cur = base_v8 if r["method"] == "v8" else counts_for(items, alerts_by[r["method"]][1])[0]
        if r["method"] != "robust_cusum":
            r["vs_plan"] = improve.paired_diff(cur, base["robust_cusum"], n_boot=1000)
        if r["method"] != "perfherder":
            r["vs_perfherder"] = improve.paired_diff(cur, base["perfherder"], n_boot=1000)
    # breakdown by project family (micro "performance*" vs system "sys-perf*")
    fam = {}
    for fam_name, pred in (
        ("performance", lambda p: p.startswith("performance")),
        ("sys-perf", lambda p: p.startswith("sys-perf")),
    ):
        idx = [i for i, it in enumerate(items) if pred(it.project)]
        fam[fam_name] = {
            n: improve.aggregate(
                counts_for([items[i] for i in idx], [alerts_by[n][1][i] for i in idx])[0]
            )["f1"]
            for n in ("robust_cusum", "improved_v4", "perfherder")
        }
        fam[fam_name]["n_series"] = len(idx)
    meta = {
        "experiment": "MongoDB M4 transfer (no tuning on MongoDB)",
        "created_at": datetime.now(UTC).isoformat(),
        "dataset": "MongoDB Performance Test Result Dataset, Zenodo 5138516 (expanded_metrics)",
        "selection": stats,
        "n_series": len(items),
        "truth_points": sum(len(i.truth) for i in items),
        "margin": MARGIN,
        "edivisive_subsample": max_edivisive,
        "by_project_family_f1": fam,
    }
    _save(out_dir, "mongodb_transfer", meta, rows)
    return {"meta": meta, "rows": rows}


def run_within(
    n_sample: int = 1000,
    n_configs: int = 200,
    seed: int = 42,
    out_dir: Path = RESULTS_DIR,
    progress=print,
) -> dict[str, Any]:
    items, _ = load_items()
    rng = np.random.default_rng(seed)
    idx = sorted(rng.choice(len(items), min(n_sample, len(items)), replace=False))
    sample = [items[i] for i in idx]
    perm = np.random.default_rng(seed + 1).permutation(len(sample))
    k = len(sample) // 2
    train = [sample[i] for i in sorted(perm[:k])]
    test = [sample[i] for i in sorted(perm[k:])]
    m = methods()
    candidates = {
        "robust_cusum": ("robust_cusum", improve.sample_configs("V1", n_configs)),
        "improved_v4": ("robust_cusum", improve.sample_configs("V4", n_configs)),
        "perfherder": ("perfherder", m["perfherder"].grid),
    }
    transfer = transfer_configs()
    rows = []
    for name, (mname, grid) in candidates.items():
        al, _ = collect_alerts(m[mname], grid, train)
        table = [counts_for(train, a)[0] for a in al]
        best = improve._best(table, list(range(len(train))))
        params = grid[best]
        test_al = collect_alerts(m[mname], [params], test)[0][0]
        lc, sc = counts_for(test, test_al)
        rows.append(_row(name, lc, sc, {"setting": "tuned on MongoDB", "params": params}))
        tr_al = collect_alerts(m[transfer[name][0]], [transfer[name][1]], test)[0][0]
        lc2, sc2 = counts_for(test, tr_al)
        rows.append(
            _row(name, lc2, sc2, {"setting": "transfer from Mozilla", "params": transfer[name][1]})
        )
        if progress:
            progress(f"{name}: tuned {rows[-2]['f1']:.3f} vs transfer {rows[-1]['f1']:.3f}")
    meta = {
        "experiment": "MongoDB M5 within-dataset tuning vs transfer",
        "created_at": datetime.now(UTC).isoformat(),
        "n_sample": len(sample),
        "n_train": len(train),
        "n_test": len(test),
        "truth_points_test": sum(len(i.truth) for i in test),
        "seed": seed,
        "n_configs": n_configs,
    }
    _save(out_dir, "mongodb_within", meta, rows)
    return {"meta": meta, "rows": rows}


def _save(out_dir: Path, name: str, meta: dict, rows: list[dict]) -> None:
    out_dir.mkdir(parents=True, exist_ok=True)
    (out_dir / f"{name}.json").write_text(
        json.dumps({"meta": meta, "rows": rows}, indent=1, default=_json_default)
    )
    _write_csv(
        out_dir / f"{name}.csv",
        [
            {
                k: (json.dumps(v, default=_json_default) if isinstance(v, dict) else v)
                for k, v in r.items()
            }
            for r in rows
        ],
    )
    (out_dir / f"{name}.md").write_text(markdown(name, meta, rows))
    _update_summary(out_dir, {name: {"meta": meta, "rows": rows}})


def _d(x):
    if not x:
        return "—"
    return f"{x['diff']:+.3f} [{x['lo']:+.3f}, {x['hi']:+.3f}]"


def markdown(name: str, meta: dict, rows: list[dict]) -> str:
    if name == "mongodb_transfer":
        head = (
            f"**MongoDB, перенесення без підгонки (M4).** {meta['n_series']} рядів MongoDB "
            f"(expanded_metrics), {meta['truth_points']} точок `true_positive`; параметри "
            "підібрано на Mozilla й не змінювались. Основна метрика — поблажлива (сповіщення біля "
            "нерозмічених точок E-Divisive не рахуються); M = 5; 95 % бутстреп-CI за рядами."
        )
        cols = "| Метод | Рядів | Precision | Recall | F1 [95 % CI] | F1 суворий | FP / 1000 | Затримка | Δ vs базовий | Δ vs Perfherder |\n|---|---|---|---|---|---|---|---|---|---|"
        lines = [head, "", cols]
        for r in rows:
            lines.append(
                f"| {r['label']} | {r['n_series']} | {_fmt(r['precision'])} | {_fmt(r['recall'])} | "
                f"**{_fmt(r['f1'])}** [{_fmt(r['f1_lo'])}, {_fmt(r['f1_hi'])}] | {_fmt(r['strict_f1'])} | "
                f"{_fmt(r['fp_per_1000'], 2)} | {_fmt(r['delay_median'], 1)} | {_d(r.get('vs_plan'))} | "
                f"{_d(r.get('vs_perfherder'))} |"
            )
        fam = meta.get("by_project_family_f1", {})
        if fam:
            lines += ["", "F1 за типом бенчмарків:", ""]
            for f, v in fam.items():
                lines.append(
                    f"- {f} ({v['n_series']} рядів): план {v['robust_cusum']:.3f}, V4 "
                    f"{v['improved_v4']:.3f}, Perfherder {v['perfherder']:.3f}"
                )
        lines += [
            "",
            "Обмеження: еталон — лише ті точки, які знайшов E-Divisive і які інженери MongoDB "
            "розмітили; зміни, пропущені E-Divisive, не розмічені, тому precision занижена, а "
            "E-Divisive має перевагу.",
        ]
        return "\n".join(lines) + "\n"
    lines = [
        f"**MongoDB, підгонка всередині набору vs перенесення (M5).** Випадкова підвибірка "
        f"{meta['n_sample']} рядів (seed {meta['seed']}): навчання {meta['n_train']}, тест "
        f"{meta['n_test']} ({meta['truth_points_test']} еталонних точок); поблажлива метрика, M = 5.",
        "",
        "| Метод | Параметри | Precision | Recall | F1 [95 % CI] | FP / 1000 | Затримка |",
        "|---|---|---|---|---|---|---|",
    ]
    for r in rows:
        lines.append(
            f"| {r['label']} | {'підібрано на MongoDB' if r['setting'].startswith('tuned') else 'з Mozilla'} | "
            f"{_fmt(r['precision'])} | {_fmt(r['recall'])} | **{_fmt(r['f1'])}** "
            f"[{_fmt(r['f1_lo'])}, {_fmt(r['f1_hi'])}] | {_fmt(r['fp_per_1000'], 2)} | "
            f"{_fmt(r['delay_median'], 1)} |"
        )
    return "\n".join(lines) + "\n"


def _nan(v):
    return None if isinstance(v, float) and math.isnan(v) else v
