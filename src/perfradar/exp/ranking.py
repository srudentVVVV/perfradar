"""Ranking experiments E4 (R(c) vs baselines) and E5 (ablation) — plan §10.

Mozilla ranking dataset (built once, cached in ``data/mozilla_ranking.json``):
  * regression alerts on ``autoland`` with a bug number, summary status not
    invalid/downstream/reassigned; one representative alert per alert summary
    (largest ``single_alert_amount_pct``);
  * culprit bugs = Bugzilla ``regressed_by`` of the summary's bug; culprit commits = candidate
    commits whose first message line mentions one of those bugs;
  * the series of the representative signature is aggregated to one point per push
    (median); tau = index of the alert push; t_alarm = tau (Mozilla's alert location is used so
    that E4 measures ranking only);
  * candidates = commits of all pushes in (push[tau - delta_before], push[t_alarm]];
    pos(c) = index of the first point whose push id >= the commit's push.

Train/test split is chronological (alert creation time): weights, the suite -> directory
mapping for F and the file history for H are learned only from earlier alerts.
"""

from __future__ import annotations

import json
import logging
import sqlite3
import statistics
import zipfile
from collections import Counter, defaultdict
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import numpy as np

from perfradar.config import RankerConfig, data_dir
from perfradar.core import rank_baselines
from perfradar.core.features import FEATURES, FileHistory, RankingContext
from perfradar.core.metrics import evaluate_ranking
from perfradar.core.ranker import RiskRanker
from perfradar.exp.detection import RESULTS_DIR, _fmt, _json_default, _update_summary, _write_csv
from perfradar.ingest.bugzilla import Bugzilla
from perfradar.ingest.http import CachedClient
from perfradar.ingest.treeherder import Treeherder, bug_ids
from perfradar.models import Commit
from perfradar.storage import repo

log = logging.getLogger(__name__)

EXCLUDED_STATUS = {1, 2, 3}  # downstream, reassigned, invalid (Treeherder codes)
MAX_CANDIDATES = 300


@dataclass
class RankCase:
    """One alert with candidates and known culprits."""

    id: str
    created: datetime
    tau: int
    positions: dict[str, int]
    candidates: list[Commit]
    culprits: set[str]
    suite: str | None = None
    meta: dict[str, Any] = field(default_factory=dict)
    prefixes: list[str] | None = None  # known component mapping (demo); else learned map


# ------------------------------------------------------------------ Mozilla dataset


def _zip_index(ts_dir: Path) -> dict[str, tuple[Path, str]]:
    idx = {}
    for z in sorted(ts_dir.glob("*.zip")):
        for n in zipfile.ZipFile(z).namelist():
            if n.endswith("_timeseries_data.csv") and "MACOSX" not in n:
                idx[n.rsplit("/", 1)[1].split("_")[0]] = (z, n)
    return idx


def _load_push_series(zpath: Path, name: str) -> list[tuple[int, datetime, float]]:
    import pandas as pd

    with zipfile.ZipFile(zpath).open(name) as f:
        df = pd.read_csv(f, usecols=["push_timestamp", "value", "push_id"])
    df = df.dropna(subset=["push_id", "value"])
    g = df.groupby("push_id").agg(ts=("push_timestamp", "min"), value=("value", "median"))
    g = g.sort_values("ts")
    return [
        (int(pid), datetime.fromisoformat(str(r.ts)).replace(tzinfo=UTC), float(r.value))
        for pid, r in g.iterrows()
    ]


def cache_path(delta_before: int = 2) -> Path:
    name = "mozilla_ranking.json" if delta_before == 2 else f"mozilla_ranking_db{delta_before}.json"
    return data_dir() / name


def build_mozilla_cases(
    conn: sqlite3.Connection,
    root: Path | None = None,
    delta_before: int = 2,
    limit: int | None = None,
    progress: Callable[[str], None] | None = None,
) -> list[RankCase]:
    import pandas as pd

    root = root or data_dir() / "zenodo_15465568"
    cache = cache_path(delta_before)
    if cache.exists():
        return load_cases(cache)
    alerts = pd.read_csv(root / "alerts_data.csv", low_memory=False)
    a = alerts[
        (alerts.alert_summary_repository == "autoland")
        & (alerts.single_alert_is_regression == True)  # noqa: E712
        & alerts.alert_summary_bug_number.notna()
        & ~alerts.alert_summary_status.isin(EXCLUDED_STATUS)
    ].copy()
    a = a.sort_values("single_alert_amount_pct", ascending=False).drop_duplicates(
        "alert_summary_id"
    )
    a = a.sort_values("alert_summary_creation_timestamp")
    if limit:
        a = a.head(limit)
    ts_dir = root / "timeseries-data"
    zidx = _zip_index(ts_dir)
    client = CachedClient(conn)
    bz, th = Bugzilla(client), Treeherder(client)
    cases: list[RankCase] = []
    stats = Counter()
    for k, (_, r) in enumerate(a.iterrows()):
        stats["alerts"] += 1
        if progress and k % 20 == 0:
            progress(f"alert {k}/{len(a)}: {dict(stats)}")
        reg_by = bz.regressed_by(int(r.alert_summary_bug_number))
        if not reg_by:
            stats["no_regressed_by"] += 1
            continue
        sig = str(int(r.signature_id))
        if sig not in zidx:
            stats["no_series"] += 1
            continue
        series = _load_push_series(*zidx[sig])
        pushes = [p for p, _, _ in series]
        push_id = int(r.alert_summary_push_id)
        if push_id not in pushes:
            stats["push_not_in_series"] += 1
            continue
        tau = pushes.index(push_id)
        if tau - delta_before < 0:
            stats["too_early"] += 1
            continue
        lo, hi = pushes[tau - delta_before], pushes[tau]
        plist = th.pushes("autoland", lo, hi)
        n_commits = sum(len(p.get("revisions") or []) for p in plist)
        if n_commits == 0 or n_commits > MAX_CANDIDATES:
            stats["window_empty_or_huge"] += 1
            continue
        th.prefetch("autoland", [r["revision"] for p in plist for r in p.get("revisions") or []])
        commits: list[Commit] = []
        positions: dict[str, int] = {}
        for p in plist:
            pos = next(i for i, q in enumerate(pushes) if q >= p["id"])
            for c in th.push_commits("autoland", p):
                commits.append(c)
                positions[c.hash] = pos
        culprits = {c.hash for c in commits if set(bug_ids(c.message)) & set(reg_by)}
        repo.upsert_commits(conn, commits)
        conn.commit()
        if not culprits:
            stats["culprit_outside_window"] += 1
        created = datetime.fromisoformat(str(r.alert_summary_creation_timestamp)[:19]).replace(
            tzinfo=UTC
        )
        cases.append(
            RankCase(
                id=str(int(r.alert_summary_id)),
                created=created,
                tau=tau,
                positions=positions,
                candidates=commits,
                culprits=culprits,
                suite=str(r.single_alert_series_signature_suite),
                meta={
                    "signature_id": sig,
                    "bug": int(r.alert_summary_bug_number),
                    "regressed_by": reg_by,
                    "push_id": push_id,
                    "framework": int(r.alert_summary_framework),
                },
            )
        )
        stats["cases"] += 1
    log.info("mozilla ranking dataset: %s", dict(stats))
    save_cases(cache, cases, dict(stats))
    return cases


def save_cases(path: Path, cases: list[RankCase], stats: dict | None = None) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    data = {
        "stats": stats or {},
        "cases": [
            {
                "id": c.id,
                "created": c.created.isoformat(),
                "tau": c.tau,
                "positions": c.positions,
                "candidates": [x.to_dict() for x in c.candidates],
                "culprits": sorted(c.culprits),
                "suite": c.suite,
                "meta": c.meta,
            }
            for c in cases
        ],
    }
    path.write_text(json.dumps(data, default=_json_default))


def load_cases(path: Path) -> list[RankCase]:
    data = json.loads(Path(path).read_text())
    out = []
    for d in data["cases"]:
        cands = []
        for x in d["candidates"]:
            x = dict(x)
            x["timestamp"] = datetime.fromisoformat(x["timestamp"]) if x["timestamp"] else None
            cands.append(Commit(**x))
        out.append(
            RankCase(
                id=d["id"],
                created=datetime.fromisoformat(d["created"]),
                tau=d["tau"],
                positions={k: int(v) for k, v in d["positions"].items()},
                candidates=cands,
                culprits=set(d["culprits"]),
                suite=d.get("suite"),
                meta=d.get("meta", {}),
            )
        )
    return out


def dataset_stats(path: Path) -> dict:
    return json.loads(Path(path).read_text()).get("stats", {})


# ------------------------------------------------------------------ learned F mapping + H


def _prefix(path: str, depth: int = 2) -> str:
    parts = path.split("/")
    return "/".join(parts[:depth]) + ("/" if len(parts) > depth else "")


def learn_component_map(cases: list[RankCase], min_count: int = 1) -> dict[str, list[str]]:
    """suite -> directory prefixes of culprit files in the given (training) cases."""
    counts: dict[str, Counter] = defaultdict(Counter)
    for c in cases:
        for cul in c.candidates:
            if cul.hash in c.culprits and c.suite:
                for f in cul.files:
                    counts[c.suite][_prefix(f)] += 1
    return {s: [p for p, n in cnt.most_common(10) if n >= min_count] for s, cnt in counts.items()}


def build_history(cases: list[RankCase]) -> FileHistory:
    h = FileHistory()
    for c in cases:
        h.add_commits(c.candidates)
        for cul in c.candidates:
            if cul.hash in c.culprits:
                h.add_culprit(cul, known_at=c.created)
    return h


def make_context(
    case: RankCase, history: FileHistory, comp_map: dict[str, list[str]] | None
) -> RankingContext:
    prefixes = comp_map.get(case.suite or "") if comp_map is not None else case.prefixes
    return RankingContext(
        tau=case.tau,
        candidates=case.candidates,
        positions=case.positions,
        component_prefixes=prefixes or None,
        history=history,
        as_of=case.created,
    )


# ------------------------------------------------------------------ evaluation


def _rank_of(order: list[str], culprits: set[str]) -> int | None:
    for i, h in enumerate(order):
        if h in culprits:
            return i + 1
    return None


def evaluate_cases(
    train: list[RankCase],
    test: list[RankCase],
    cfg: RankerConfig | None = None,
    use_component_map: bool = True,
) -> dict[str, Any]:
    cfg = cfg or RankerConfig()
    history = build_history(train + test)  # queried strictly as of each alert -> no leakage
    comp_map = learn_component_map(train) if use_component_map else None
    train_ctx = [(make_context(c, history, comp_map), c.culprits) for c in train if c.culprits]
    test_cases = [c for c in test if c.culprits]
    test_ctx = [make_context(c, history, comp_map) for c in test_cases]
    n_cand = [len(c.candidates) for c in test_cases]

    rows: list[dict[str, Any]] = []

    def add(name: str, label: str, orders: list[list[str]], extra: dict | None = None) -> None:
        ranks = [_rank_of(o, c.culprits) for o, c in zip(orders, test_cases, strict=True)]
        s = evaluate_ranking(ranks, n_cand).to_dict()
        rows.append({"method": name, "label": label, **s, **(extra or {})})

    default = RiskRanker(cfg)
    add(
        "risk_default",
        "R(c), ваги за замовчуванням",
        [[r.commit.hash for r in default.rank(x)] for x in test_ctx],
        {"weights": default.weights},
    )
    fitted = RiskRanker(cfg)
    w = fitted.fit(train_ctx)
    add(
        "risk_fitted",
        "R(c), ваги навчено (LogReg)",
        [[r.commit.hash for r in fitted.rank(x)] for x in test_ctx],
        {"weights": w, "fit_info": fitted.fit_info},
    )
    add("last_commit", "Останній коміт у вікні", [rank_baselines.last_commit(x) for x in test_ctx])
    add("only_t", "Лише T", [rank_baselines.only_t(x, default.extractor) for x in test_ctx])
    add("only_size", "Лише розмір змін", [rank_baselines.only_size(x) for x in test_ctx])
    # random: expectation over 100 seeded permutations per alert
    stats = [
        rank_baselines.random_rank_stats(
            len(c.candidates), len(c.culprits & {x.hash for x in c.candidates}), 100, 42 + i
        )
        for i, c in enumerate(test_cases)
    ]
    if stats:
        arr = np.asarray(stats)
        rows.append(
            {
                "method": "random",
                "label": "Випадковий порядок (100 перестановок)",
                "n": len(test_cases),
                "top1": float(arr[:, 0].mean()),
                "top3": float(arr[:, 1].mean()),
                "top5": float(arr[:, 2].mean()),
                "mrr": float(arr[:, 3].mean()),
                "mean_candidates": float(np.mean(n_cand)),
            }
        )

    # E5 ablation: remove one feature; weights re-fitted without it on the training part
    ablation = []
    for drop in FEATURES:
        base_w = dict(fitted.weights)
        r = RiskRanker(cfg)
        r.fit(train_ctx, drop=[drop])
        if sum(r.weights.values()) == 0:  # fit failed -> renormalise fitted weights
            base_w[drop] = 0
            s = sum(base_w.values()) or 1
            r.weights = {k: v / s for k, v in base_w.items()}
        r.weights[drop] = 0.0
        ranks = [
            _rank_of([x.commit.hash for x in r.rank(ctx)], c.culprits)
            for ctx, c in zip(test_ctx, test_cases, strict=True)
        ]
        s = evaluate_ranking(ranks, n_cand).to_dict()
        ablation.append({"variant": f"без {drop}", "drop": drop, **s, "weights": r.weights})
    full = next(x for x in rows if x["method"] == "risk_fitted")
    ablation.insert(
        0,
        {
            "variant": "повна модель",
            "drop": "",
            **{k: full[k] for k in ("n", "top1", "top3", "top5", "mrr", "mean_candidates")},
            "weights": full["weights"],
        },
    )

    return {
        "rows": rows,
        "ablation": ablation,
        "n_train": len(train),
        "n_train_with_culprit": len(train_ctx),
        "n_test": len(test),
        "n_test_with_culprit": len(test_cases),
        "component_map_size": len(comp_map or {}),
        "median_candidates_test": statistics.median(n_cand) if n_cand else 0,
        "mean_culprit_share_test": float(
            np.mean([len(c.culprits) / len(c.candidates) for c in test_cases])
        )
        if test_cases
        else 0.0,
    }


def chrono_split(
    cases: list[RankCase], ratio: float = 0.5
) -> tuple[list[RankCase], list[RankCase]]:
    cs = sorted(cases, key=lambda c: c.created)
    k = int(round(len(cs) * ratio))
    return cs[:k], cs[k:]


def run_e4(
    conn: sqlite3.Connection,
    dataset: str = "mozilla",
    ratio: float = 0.5,
    out_dir: Path = RESULTS_DIR,
    progress: Callable[[str], None] | None = None,
    cases: list[RankCase] | None = None,
    delta_before: int = 2,
) -> dict[str, Any]:
    out_dir.mkdir(parents=True, exist_ok=True)
    if cases is None:
        if dataset == "mozilla":
            cases = build_mozilla_cases(conn, delta_before=delta_before, progress=progress)
        else:
            from perfradar.exp.demo_ranking import demo_cases

            cases = demo_cases()
    if dataset == "demo":
        # a handful of alerts: no training, evaluate default weights on all of them
        train, test = [], cases
        res = evaluate_cases(train, test, use_component_map=False)
    else:
        train, test = chrono_split(cases, ratio)
        res = evaluate_cases(train, test)
    stats_path = cache_path(delta_before)
    meta = {
        "experiment": "E4/E5",
        "dataset": dataset,
        "created_at": datetime.now(UTC).isoformat(),
        "split": "chronological",
        "ratio": ratio,
        "delta_before": delta_before,
        "n_cases": len(cases),
        "n_with_culprit": sum(1 for c in cases if c.culprits),
        "build_stats": dataset_stats(stats_path)
        if dataset == "mozilla" and stats_path.exists()
        else {},
        "median_candidates_all": statistics.median([len(c.candidates) for c in cases])
        if cases
        else 0,
        **{k: v for k, v in res.items() if k not in ("rows", "ablation")},
    }
    tag = dataset if delta_before == 2 or dataset != "mozilla" else f"{dataset}_db{delta_before}"
    (out_dir / f"e4_ranking_{tag}.json").write_text(
        json.dumps({"meta": meta, **res}, indent=1, default=_json_default)
    )
    _write_csv(
        out_dir / f"table2_ranking_{tag}.csv",
        [{k: v for k, v in r.items() if k not in ("weights", "fit_info")} for r in res["rows"]],
    )
    _write_csv(
        out_dir / f"table3_ablation_{tag}.csv",
        [{k: v for k, v in r.items() if k != "weights"} for r in res["ablation"]],
    )
    (out_dir / f"table2_ranking_{tag}.md").write_text(table2_markdown(res["rows"], meta))
    (out_dir / f"table3_ablation_{tag}.md").write_text(table3_markdown(res["ablation"], meta))
    _update_summary(
        out_dir, {f"e4_{tag}": {"meta": meta, "rows": res["rows"], "ablation": res["ablation"]}}
    )
    return {"meta": meta, **res}


DATASET_LABEL = {
    "mozilla": "сповіщення Mozilla autoland з еталоном через Bugzilla regressed_by",
    "demo": "демо-репозиторій perfradar-demo",
}


def table2_markdown(rows: list[dict], meta: dict) -> str:
    lines = [
        "**Таблиця 2.** Ранжування комітів-кандидатів "
        f"({DATASET_LABEL.get(meta['dataset'], meta['dataset'])}; "
        f"хронологічне розбиття: навчання — {meta['n_train_with_culprit']} сповіщень, тест — "
        f"{meta['n_test_with_culprit']} сповіщень із винним комітом у вікні кандидатів).",
        "",
        "| Метод | Top-1 | Top-3 | Top-5 | MRR | Середня кількість кандидатів |",
        "|---|---|---|---|---|---|",
    ]
    for r in rows:
        lines.append(
            f"| {r['label']} | {_fmt(r['top1'])} | {_fmt(r['top3'])} | {_fmt(r['top5'])} | "
            f"{_fmt(r['mrr'])} | {_fmt(r['mean_candidates'], 1)} |"
        )
    if meta.get("median_candidates_test") is not None:
        lines += [
            "",
            f"Медіана кандидатів на сповіщення — {meta['median_candidates_test']}; у середньому "
            f"{100 * meta.get('mean_culprit_share_test', 0):.0f} % кандидатів належать до винного "
            "бага (зміна часто складається з кількох комітів), тому навіть випадковий порядок має "
            "високий Top-3. Порівнювати слід насамперед Top-1 і MRR.",
        ]
    fitted = next((r for r in rows if r["method"] == "risk_fitted"), None)
    if fitted:
        w = fitted["weights"]
        lines += ["", "Навчені ваги: " + ", ".join(f"{k} = {w[k]:.2f}" for k in FEATURES) + "."]
        zeroed = (fitted.get("fit_info") or {}).get("zeroed")
        if zeroed:
            lines.append(f"Від'ємні коефіцієнти обнулено: {', '.join(zeroed)}.")
    return "\n".join(lines) + "\n"


def table3_markdown(rows: list[dict], meta: dict) -> str:
    lines = [
        "**Таблиця 3.** Абляція моделі R(c) "
        f"({DATASET_LABEL.get(meta['dataset'], meta['dataset'])}; "
        "ваги перенавчено без відповідної ознаки).",
        "",
        "| Варіант | Top-1 | Top-3 | Top-5 | MRR |",
        "|---|---|---|---|---|",
    ]
    for r in rows:
        lines.append(
            f"| {r['variant']} | {_fmt(r['top1'])} | {_fmt(r['top3'])} | {_fmt(r['top5'])} | "
            f"{_fmt(r['mrr'])} |"
        )
    return "\n".join(lines) + "\n"


# ------------------------------------------------------------------ R1: wider candidate windows


def run_r1(windows: tuple[int, ...] = (2, 5, 10), out_dir: Path = RESULTS_DIR) -> dict[str, Any]:
    """Compare R(c) and baselines on the SAME alerts with wider candidate windows.

    Only alerts that exist in every window's dataset and whose culprit lies in the narrowest
    window are used, so differences come from the number of candidates only."""
    sets = {
        w: {c.id: c for c in load_cases(cache_path(w))} for w in windows if cache_path(w).exists()
    }
    if len(sets) < 2:
        raise RuntimeError("build the datasets first: run_ranking.py --delta-before N")
    base_w = min(sets)
    common = [
        i for i, c in sets[base_w].items() if c.culprits and all(i in s for s in sets.values())
    ]
    rows = []
    keep = ("risk_fitted", "risk_default", "only_t", "last_commit", "only_size", "random")
    for w, s in sorted(sets.items()):
        cases = [s[i] for i in common]
        train, test = chrono_split(cases)
        res = evaluate_cases(train, test)
        med = statistics.median([len(c.candidates) for c in test if c.culprits])
        for r in res["rows"]:
            if r["method"] in keep:
                rows.append(
                    {
                        "delta_before": w,
                        "method": r["method"],
                        "label": r["label"],
                        "median_candidates": med,
                        "top1": r["top1"],
                        "top3": r["top3"],
                        "top5": r["top5"],
                        "mrr": r["mrr"],
                        "n_test": r["n"],
                        "weights": r.get("weights"),
                    }
                )
    meta = {
        "experiment": "R1",
        "created_at": datetime.now(UTC).isoformat(),
        "n_common_alerts": len(common),
        "note": f"Ті самі {len(common)} сповіщень Mozilla (винний коміт у вікні delta_before = "
        f"{base_w}); хронологічне розбиття 50/50; ширше вікно додає лише кандидатів.",
    }
    lines = [
        "**R1.** Ранжування при ширшому вікні кандидатів. " + meta["note"],
        "",
        "| delta_before | Метод | Кандидатів (медіана) | Top-1 | Top-3 | Top-5 | MRR |",
        "|---|---|---|---|---|---|---|",
    ]
    for r in rows:
        lines.append(
            f"| {r['delta_before']} | {r['label']} | {r['median_candidates']} | {_fmt(r['top1'])} "
            f"| {_fmt(r['top3'])} | {_fmt(r['top5'])} | {_fmt(r['mrr'])} |"
        )
    fitted = [r for r in rows if r["method"] == "risk_fitted" and r["weights"]]
    if fitted:
        lines += ["", "Навчені ваги:"] + [
            f"- delta_before = {r['delta_before']}: "
            + ", ".join(f"{k} = {v:.2f}" for k, v in r["weights"].items())
            for r in fitted
        ]
    out_dir.mkdir(parents=True, exist_ok=True)
    (out_dir / "r1_windows.md").write_text("\n".join(lines) + "\n")
    _write_csv(
        out_dir / "r1_windows.csv", [{k: v for k, v in r.items() if k != "weights"} for r in rows]
    )
    _update_summary(out_dir, {"r1": {"meta": meta, "rows": rows}})
    return {"meta": meta, "rows": rows}
