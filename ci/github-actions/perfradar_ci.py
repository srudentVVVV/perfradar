"""Helpers for the PerfRadar workflow (.github/workflows/perfradar.yml). Standard library only.

append   add the medians from a pytest-benchmark JSON to history.csv (one row per benchmark)
summary  turn PerfRadar's report.json into Markdown for $GITHUB_STEP_SUMMARY
check    exit 1 if an alert was confirmed on a revision measured in this run
"""

from __future__ import annotations

import argparse
import csv
import json
import os
from pathlib import Path

HEADER = ["series", "revision", "timestamp", "value", "unit"]


def append(bench: Path, history: Path, rev: str, ts: str) -> None:
    data = json.loads(bench.read_text())
    new = not history.exists() or history.stat().st_size == 0
    rows = []
    if not new:
        with history.open(newline="") as f:
            rows = [r for r in csv.DictReader(f) if r["revision"] != rev]  # re-run replaces
    for b in data["benchmarks"]:
        rows.append(
            {
                "series": b["name"],
                "revision": rev,
                "timestamp": ts,
                "value": f"{b['stats']['median'] * 1000:.6f}",
                "unit": "ms",
            }
        )
    with history.open("w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=HEADER)
        w.writeheader()
        w.writerows(rows)
    print(f"history: {len({r['revision'] for r in rows})} revisions, {len(rows)} rows")


def read_revs(path: Path | None) -> set[str]:
    if path is None or not path.exists():
        return set()
    return {line.strip() for line in path.read_text().splitlines() if line.strip()}


def split_alerts(r: dict, new_revs: set[str]) -> tuple[list, list]:
    """(new, known): an alert is new if it was confirmed on a revision measured in this run."""
    new, known = [], []
    for s in r["series"]:
        for a in s["alerts"]:
            (new if a.get("revision_alarm") in new_revs else known).append((s, a))
    return new, known


def _table(items: list, repo_url: str) -> list[str]:
    lines = [
        "| Бенчмарк | Ефект | p-value | τ̂ → t_alarm | Найімовірніші коміти |",
        "|---|---|---|---|---|",
    ]
    for s, a in items:
        top = []
        for rc in a.get("ranking", [])[:3]:
            h = rc["commit"]["hash"]
            msg = (rc["commit"].get("message") or "").splitlines()
            title = msg[0][:60] if msg else ""
            top.append(f"[`{h[:8]}`]({repo_url}/commit/{h}) {title} (R={rc['score']:.2f})")
        lines.append(
            f"| `{s['name']}` | **{100 * a['effect']:+.1f} %** | {a['p_value']:.1e} | "
            f"{a['tau']} → {a['t_alarm']} | {'<br>'.join(top) or '—'} |"
        )
    return lines


def summary(report: Path, history: Path, repo_url: str, new_revs_file: Path | None = None) -> str:
    n_rev = 0
    if history.exists():
        with history.open(newline="") as f:
            n_rev = len({r["revision"] for r in csv.DictReader(f)})
    new_revs = read_revs(new_revs_file)
    lines = ["## PerfRadar", ""]
    if not report.exists():
        if n_rev < 20:
            msg = (
                f"Ревізій в історії: **{n_rev}**. Потрібно щонайменше 20, "
                "щоб детектор вивчив «норму»; аналіз поки пропущено."
            )
        else:
            msg = "Аналіз не виконано (див. лог кроку PerfRadar)."
        return "\n".join(lines + [msg]) + "\n"
    r = json.loads(report.read_text())
    new, known = split_alerts(r, new_revs)
    lines.append(
        f"Ревізій в історії: **{n_rev}** (у цьому запуску проміряно: **{len(new_revs)}**), "
        f"рядів: **{r['n_series']}**, сповіщень: **{r['n_alerts']}** (нових: **{len(new)}**)."
    )
    for w in r.get("warnings") or []:
        lines.append(f"> {w}")
    lines.append("")
    if new:
        lines += ["### ❌ Нові регресії (підтверджені на комітах цього запуску)", ""]
        lines += _table(new, repo_url)
    else:
        lines.append("Нових регресій не виявлено ✅")
    if known:
        lines += [
            "",
            "<details><summary>Відомі регресії з попередньої історії: "
            f"{len(known)} (не впливають на статус запуску)</summary>",
            "",
        ]
        lines += _table(known, repo_url) + ["", "</details>"]
    lines += ["", "Повний звіт з графіками — артефакт **perfradar-report** (report.html)."]
    return "\n".join(lines) + "\n"


def check(report: Path, new_revs_file: Path) -> int:
    if not report.exists():
        print("no report.json (analysis skipped): nothing to check")
        return 0
    new, known = split_alerts(json.loads(report.read_text()), read_revs(new_revs_file))
    for s, a in new:
        rev = a["revision_alarm"][:8]
        print(f"::error::Регресія {100 * a['effect']:+.1f} % у {s['name']}, підтверджена на {rev}")
    print(f"new alerts: {len(new)}, known alerts: {len(known)}")
    return 1 if new else 0


def main() -> None:
    ap = argparse.ArgumentParser()
    sub = ap.add_subparsers(dest="cmd", required=True)
    a = sub.add_parser("append")
    a.add_argument("--bench", type=Path, required=True)
    a.add_argument("--history", type=Path, required=True)
    a.add_argument("--rev", required=True)
    a.add_argument("--ts", required=True)
    s = sub.add_parser("summary")
    s.add_argument("--report", type=Path, required=True)
    s.add_argument("--history", type=Path, required=True)
    s.add_argument("--repo-url", default=os.environ.get("REPO_URL", ""))
    s.add_argument("--new-revs", type=Path, default=None)
    c = sub.add_parser("check")
    c.add_argument("--report", type=Path, required=True)
    c.add_argument("--new-revs", type=Path, required=True)
    args = ap.parse_args()
    if args.cmd == "append":
        append(args.bench, args.history, args.rev, args.ts)
    elif args.cmd == "summary":
        print(summary(args.report, args.history, args.repo_url, args.new_revs))
    else:
        raise SystemExit(check(args.report, args.new_revs))


if __name__ == "__main__":
    main()
