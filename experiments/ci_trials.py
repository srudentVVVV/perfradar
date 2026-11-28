"""CI/CD trials on a fork of markdown-it-py (DOCS.md §5.11).

Collects the `perfradar-report` artifacts of the GitHub Actions runs (workflow
`ci/github-actions/perfradar.yml`, self-hosted runner) into experiments/results/:

  ci_markdown_it.json          trials, alerts with suspected commits, chart data
  ci_markdown_it_history.csv   the full benchmark history after the last trial
  ci_markdown_it_report.html   PerfRadar HTML report of the last trial
  ci_markdown_it/<trial>.json  report.json of every trial (archive)

and, with --tag-db, marks the matching runs in the local database (params.ci_trial and a
readable input name) so that /runs shows them as examples with a "CI/CD" badge.

    python experiments/ci_trials.py --artifacts ~/Downloads [--tag-db]
"""

from __future__ import annotations

import argparse
import csv
import json
import os
import shutil
import sqlite3
import statistics
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
RESULTS = ROOT / "experiments" / "results"
REPO_URL = "https://github.com/vvasylykha/markdown-it-py"
UPSTREAM = "https://github.com/executablebooks/markdown-it-py"
MIN_HISTORY = 20

# One entry per GitHub Actions run of the workflow, in chronological order.
# measured = revisions benchmarked in that run (backfill N, or the commits of the push);
# fail_rule = rule the workflow used then: "any" (--fail-on-alert on the whole history)
# or "new" (only alerts confirmed on revisions measured in this run).
TRIALS = [
    {
        "key": "t0_first_push",
        "title": "Перший push із workflow",
        "what": "Workflow додано у форк; проміряно лише HEAD.",
        "event": "push",
        "gh_run": 46175939508,
        "head": "41c5bb2b9d219f5924327ac55e3cec93c1c51cfe",
        "conclusion": "success",
        "measured": 1,
        "fail_rule": "any",
        "artifact": None,
    },
    {
        "key": "t1_backfill_50",
        "title": "Backfill 50 комітів",
        "what": "Ручний запуск: проміряно 50 останніх комітів master (2025–2026).",
        "event": "workflow_dispatch",
        "gh_run": 46176166150,
        "head": "41c5bb2b9d219f5924327ac55e3cec93c1c51cfe",
        "conclusion": "success",
        "measured": 50,
        "fail_rule": "any",
        "artifact": "perfradar-report-50",
    },
    {
        "key": "t2_backfill_200",
        "title": "Backfill 200 комітів",
        "what": "Ручний запуск: проміряно 200 останніх комітів (з 2021 р.).",
        "event": "workflow_dispatch",
        "gh_run": 46177322980,
        "head": "41c5bb2b9d219f5924327ac55e3cec93c1c51cfe",
        "conclusion": "failure",
        "measured": 200,
        "fail_rule": "any",
        "artifact": "perfradar-report-200",
    },
    {
        "key": "t3_regression",
        "title": "Навмисна регресія",
        "what": "Push 4 комітів: escapeHtml із вкладеним циклом (≈×1,55) і ще 3 коміти.",
        "event": "push",
        "gh_run": 46182215977,
        "head": "54b6dfefc9bd7e7ee16b4b2258b2d848792530cc",
        "conclusion": "failure",
        "measured": 4,
        "fail_rule": "any",
        "artifact": "perfradar-report-issue",
    },
    {
        "key": "t4_revert",
        "title": "Revert регресії",
        "what": "Push revert-коміту: час повернувся до норми.",
        "event": "push",
        "gh_run": 46183317489,
        "head": "e3398955d6d5f67cdaac8f70b41eaef5730b9178",
        "conclusion": "failure",
        "measured": 1,
        "fail_rule": "any",
        "artifact": "perfradar-report-revert",
    },
    {
        "key": "t5_new_only",
        "title": "Правило «лише нові регресії»",
        "what": "Push зміни workflow: червоний статус лише за тривог на нових комітах.",
        "event": "push",
        "gh_run": 46184292045,
        "head": "e0ecefce3fc44556a8dc152e744786271d826583",
        "conclusion": "success",
        "measured": 1,
        "fail_rule": "new",
        "artifact": "perfradar-report-fix",
    },
]
# commit that introduced the deliberate regression and its revert
DELIBERATE = "aab307a45c436094afeed00de6aaeec4134366f3"
REVERT = "e3398955d6d5f67cdaac8f70b41eaef5730b9178"
# known causes of the regressions found in the history (ground truth for the ranking):
# the deliberate commit, and upstream PR #212 (Token -> dataclass, fixed by #214 __slots__)
KNOWN_CULPRITS = {
    DELIBERATE: "навмисна регресія (escapeHtml)",
    "6649229ed39e711d8ba9d8a29a1081897d0d864f": "upstream #212: Token → dataclass",
}


def _find(art: Path, name: str) -> Path:
    hits = sorted(art.rglob(name))
    if not hits:
        raise SystemExit(f"{name} not found in {art}")
    return hits[0]


def _history(path: Path) -> list[dict]:
    with path.open(newline="") as f:
        return list(csv.DictReader(f))


def _alert_row(series: dict, a: dict, new_revs: set[str]) -> dict:
    ranked = [r["commit"]["hash"] for r in a.get("ranking", [])]
    culprit = next((h for h in ranked if h in KNOWN_CULPRITS), None)
    return {
        "culprit": culprit,
        "culprit_label": KNOWN_CULPRITS.get(culprit),
        "culprit_rank": ranked.index(culprit) + 1 if culprit else None,
        "series": series["name"],
        "tau": a["tau"],
        "t_alarm": a["t_alarm"],
        "effect": a["effect"],
        "p_value": a["p_value"],
        "revision_tau": a["revision_tau"],
        "revision_alarm": a["revision_alarm"],
        "new": a["revision_alarm"] in new_revs,
        "n_candidates": a.get("n_candidates"),
        "ranking": [
            {
                "rank": r["rank"],
                "score": r["score"],
                "components": r["components"],
                "hash": r["commit"]["hash"],
                "message": (r["commit"].get("message") or "").splitlines()[0][:100],
                "author": r["commit"].get("author"),
                "timestamp": r["commit"].get("timestamp"),
            }
            for r in a.get("ranking", [])[:5]
        ],
    }


def build(artifacts: Path) -> dict:
    out_trials = []
    last = None
    for t in TRIALS:
        row = {k: v for k, v in t.items() if k != "artifact"}
        row["gh_url"] = f"{REPO_URL}/actions/runs/{t['gh_run']}"
        if t["artifact"] is None:
            row.update(n_revisions=t["measured"], analyzed=False, n_alerts=0, n_new=0)
            row["status_new_rule"] = "success"
            out_trials.append(row)
            continue
        art = artifacts / t["artifact"]
        report = json.loads(_find(art, "report.json").read_text())
        hist = _history(_find(art, "history.csv"))
        # history.csv keeps re-measured revisions at the end, so the last `measured` rows
        # are exactly the revisions benchmarked in this run (one series)
        new_revs = {r["revision"] for r in hist[-t["measured"] :]}
        alerts = [_alert_row(s, a, new_revs) for s in report["series"] for a in s["alerts"]]
        n_new = sum(a["new"] for a in alerts)
        row.update(
            run_id=report["run_id"],
            n_revisions=len({r["revision"] for r in hist}),
            analyzed=len(hist) >= MIN_HISTORY,
            n_alerts=report["n_alerts"],
            n_new=n_new,
            status_new_rule="failure" if n_new else "success",
            alerts=[
                {k: a[k] for k in ("tau", "t_alarm", "effect", "revision_alarm", "new")}
                for a in alerts
            ],
        )
        out_trials.append(row)
        last = (t, art, report, hist, alerts)

    t, art, report, hist, alerts = last
    values = [float(r["value"]) for r in hist]
    revs = [r["revision"] for r in hist]
    i_reg, i_rev = revs.index(DELIBERATE), revs.index(REVERT)
    before = statistics.median(values[max(0, i_reg - 10) : i_reg])
    during = statistics.median(values[i_reg:i_rev])
    after = values[i_rev:]
    final = {
        "trial": t["key"],
        "run_id": report["run_id"],
        "series": hist[0]["series"],
        "unit": hist[0]["unit"],
        "n_points": len(values),
        "first_timestamp": hist[0]["timestamp"],
        "last_timestamp": hist[-1]["timestamp"],
        "alerts": [_alert_row(s, a, set()) for s in report["series"] for a in s["alerts"]],
        "chart": {
            "values": values,
            "revisions": [r[:8] for r in revs],
            "alerts": [{"tau": a["tau"], "t_alarm": a["t_alarm"]} for a in alerts],
            "marks": [
                {"name": "навмисна регресія", "x": [i_reg], "symbol": "x"},
                {"name": "revert", "x": [i_rev], "symbol": "circle-open"},
            ],
            "x_title": "Ревізія (хронологічно)",
            "y_title": f"{hist[0]['series']}, {hist[0]['unit']} (медіана ≥ 20 повторів)",
        },
        "deliberate": {
            "commit": DELIBERATE,
            "revert": REVERT,
            "median_before": before,
            "median_during": during,
            "after_revert": after,
            "slowdown": during / before,
        },
    }
    return {
        "meta": {
            "fork": REPO_URL,
            "upstream": UPSTREAM,
            "benchmark": "benchmarking/bench_core.py::test_spec — рендеринг CommonMark spec.md",
            "runner": "self-hosted (Linux X64), pytest-benchmark, ≥ 20 повторів, медіана",
            "workflow": "ci/github-actions/perfradar.yml",
            "detector": report["params"]["config"]["detector"]["variant"],
            "window": report["params"]["config"]["detector"]["window"],
            "min_history": MIN_HISTORY,
        },
        "trials": out_trials,
        "final": final,
    }, art


def tag_db(db: Path, result: dict) -> int:
    con = sqlite3.connect(db)
    n = 0
    for t in result["trials"]:
        rid = t.get("run_id")
        if not rid:
            continue
        row = con.execute("SELECT params FROM runs WHERE id = ?", (rid,)).fetchone()
        if row is None:
            continue
        params = json.loads(row[0] or "{}")
        params["ci_trial"] = t["title"]
        con.execute(
            "UPDATE runs SET params = ?, input_name = ? WHERE id = ?",
            (json.dumps(params), f"markdown-it-py — {t['title'].lower()}", rid),
        )
        n += 1
    con.commit()
    con.close()
    return n


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--artifacts", type=Path, default=Path.home() / "Downloads")
    ap.add_argument("--tag-db", action="store_true")
    ap.add_argument(
        "--db", type=Path, default=Path(os.environ.get("PERFRADAR_DB", ROOT / "data/perfradar.db"))
    )
    args = ap.parse_args()

    result, last_art = build(args.artifacts)
    (RESULTS / "ci_markdown_it.json").write_text(json.dumps(result, ensure_ascii=False, indent=1))
    shutil.copy(_find(last_art, "history.csv"), RESULTS / "ci_markdown_it_history.csv")
    shutil.copy(_find(last_art, "report.html"), RESULTS / "ci_markdown_it_report.html")
    arch = RESULTS / "ci_markdown_it"
    arch.mkdir(exist_ok=True)
    for t in TRIALS:
        if t["artifact"]:
            shutil.copy(
                _find(args.artifacts / t["artifact"], "report.json"), arch / f"{t['key']}.json"
            )
    print(f"trials: {len(result['trials'])}, final points: {result['final']['n_points']}")
    for t in result["trials"]:
        print(
            f"  {t['key']:<18} {t['conclusion']:<8} revisions={t['n_revisions']:<4} "
            f"alerts={t['n_alerts']} new={t['n_new']} new-rule={t['status_new_rule']}"
        )
    if args.tag_db:
        print(f"tagged runs in {args.db}: {tag_db(args.db, result)}")


if __name__ == "__main__":
    main()
