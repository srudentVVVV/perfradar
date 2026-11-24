"""E6: the CI demo repository (demo/) — detected regressions and rank of the culprit commit.

Also provides ``demo_cases`` so that E4/E5 can be run on the demo (``--dataset demo``).
With only a few deliberate regressions the demo is an illustration, not a statistical test.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from perfradar.config import PROJECT_ROOT, load_config
from perfradar.exp.detection import RESULTS_DIR, _update_summary
from perfradar.exp.ranking import RankCase

DEMO = PROJECT_ROOT / "demo"
WORKDIR = DEMO / "workdir"


def _analyze(history: Path, repo: Path, components: Path):
    from perfradar import service
    from perfradar.storage import db

    return service.analyze_files(
        history,
        history.name,
        repo_path=repo,
        components=components,
        conn=db.connect(":memory:"),
        source="ci",
    )


def demo_cases(workdir: Path = WORKDIR) -> list[RankCase]:
    from perfradar import service
    from perfradar.ingest import csv_json
    from perfradar.ingest.git_repo import commits_between

    truth = json.loads((workdir / "ground_truth.json").read_text())
    culprits = {c["benchmark"]: c["hash"] for c in truth["culprits"]}
    comps = csv_json.load_components(DEMO / "components.yaml")
    data = csv_json.load_measurements(workdir / "history.csv")
    res = _analyze(workdir / "history.csv", workdir / "perfradar-demo", DEMO / "components.yaml")
    first = next(iter(data.values()))
    commits, _ = commits_between(
        workdir / "perfradar-demo", first.revisions[0], first.revisions[-1]
    )
    cases = []
    for s in res.series:
        sd = data[s.series.name]
        positions = service.commit_positions(commits, sd.revisions, sd.timestamps)
        for a in s.alerts:
            cands = service.candidates_for(
                a.alert, commits, positions, load_config().ranker.delta_before
            )
            cases.append(
                RankCase(
                    id=f"{s.series.name}@{a.alert.tau}",
                    created=s.timestamps[a.alert.t_alarm] or datetime.now(UTC),
                    tau=a.alert.tau,
                    positions={c.hash: positions[c.hash] for c in cands},
                    candidates=cands,
                    culprits={culprits[s.series.name]} if s.series.name in culprits else set(),
                    suite=s.series.name,
                    prefixes=comps.get(s.series.name),
                )
            )
    return cases


def run_e6(workdir: Path = WORKDIR, out_dir: Path = RESULTS_DIR) -> dict[str, Any]:
    """Analyze the demo history and report each regression with the rank of its culprit."""
    truth = json.loads((workdir / "ground_truth.json").read_text())
    res = _analyze(workdir / "history.csv", workdir / "perfradar-demo", DEMO / "components.yaml")
    rows = []
    found = set()
    for s in res.series:
        for a in s.alerts:
            cul = next((c for c in truth["culprits"] if c["benchmark"] == s.series.name), None)
            rank = None
            if cul:
                rank = next((r.rank for r in a.ranking if r.commit.hash == cul["hash"]), None)
                found.add(cul["hash"])
            rows.append(
                {
                    "benchmark": s.series.name,
                    "culprit_index": cul["index"] if cul else None,
                    "culprit": (cul["message"] if cul else "— (хибне сповіщення)"),
                    "tau": a.alert.tau,
                    "t_alarm": a.alert.t_alarm,
                    "delay_from_culprit": a.alert.t_alarm - cul["index"] if cul else None,
                    "effect_pct": 100 * a.alert.effect,
                    "p_value": a.alert.p_value,
                    "n_candidates": a.n_candidates,
                    "culprit_rank": rank,
                    "top1": a.ranking[0].commit.message.splitlines()[0] if a.ranking else None,
                }
            )
    missed = [c for c in truth["culprits"] if c["hash"] not in found]
    cfg = load_config()
    lines = [
        "**E6.** Демо в CI: репозиторій `perfradar-demo` "
        f"({truth['n_commits']} комітів, {len(truth['culprits'])} навмисні регресії, "
        "бенчмарки pytest-benchmark).",
        "",
        "| Бенчмарк | Винний коміт (№) | τ̂ | t_alarm | Затримка від коміту | Ефект | p-value | "
        "Кандидатів | Місце винного коміту |",
        "|---|---|---|---|---|---|---|---|---|",
    ]
    for r in rows:
        lines.append(
            f"| {r['benchmark']} | {r['culprit']} ({r['culprit_index']}) | {r['tau']} | "
            f"{r['t_alarm']} | {r['delay_from_culprit']} | {r['effect_pct']:+.1f} % | "
            f"{r['p_value']:.1e} | {r['n_candidates']} | **{r['culprit_rank'] or '—'}** |"
        )
    for c in missed:
        lines.append(
            f"| {c['benchmark']} | {c['message']} ({c['index']}) | не виявлено | | | | | | |"
        )
    lines += [
        "",
        f"Параметри детектора за замовчуванням (W = {cfg.detector.window}, "
        f"h0 = {cfg.detector.h0}); "
        "ваги R(c) за замовчуванням; мапінг компонентів — `demo/components.yaml`.",
    ]
    out_dir.mkdir(parents=True, exist_ok=True)
    (out_dir / "e6_demo.md").write_text("\n".join(lines) + "\n")
    data = {"rows": rows, "missed": missed, "n_commits": truth["n_commits"]}
    (out_dir / "e6_demo.json").write_text(json.dumps(data, indent=1, default=str))
    _update_summary(out_dir, {"e6": data})
    return data
