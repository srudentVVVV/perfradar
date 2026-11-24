"""Run the pytest-benchmark suite on every commit of the demo repo -> history.csv.

Each commit is checked out into a temporary git worktree; the median of each benchmark (in
microseconds) becomes one point of the series ``<benchmark name>``.

Usage: python demo/run_history.py [--repo demo/workdir/perfradar-demo]
       [--out demo/workdir/history.csv] [--upto N]   # --upto: only the first N commits
"""

from __future__ import annotations

import argparse
import csv
import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent


def git(repo: Path, *args: str) -> str:
    return subprocess.run(
        ["git", *args], cwd=repo, check=True, capture_output=True, text=True
    ).stdout.strip()


def bench_commit(repo: Path, rev: str, rounds: int) -> dict[str, float]:
    with tempfile.TemporaryDirectory() as tmp:
        wt = Path(tmp) / "wt"
        git(repo, "worktree", "add", "-q", "--detach", str(wt), rev)
        try:
            out = Path(tmp) / "bench.json"
            env = {**os.environ, "PYTHONPATH": str(wt), "PYTHONDONTWRITEBYTECODE": "1"}
            subprocess.run(
                [
                    sys.executable,
                    "-m",
                    "pytest",
                    str(wt / "benchmarks"),
                    "-q",
                    "-p",
                    "no:cacheprovider",
                    f"--benchmark-json={out}",
                    f"--benchmark-min-rounds={rounds}",
                    "--benchmark-max-time=0.5",
                    "--benchmark-disable-gc",
                    "--benchmark-warmup=on",
                ],
                cwd=wt,
                env=env,
                check=True,
                capture_output=True,
                text=True,
            )
            data = json.loads(out.read_text())
            return {b["name"]: b["stats"]["median"] * 1e6 for b in data["benchmarks"]}
        finally:
            git(repo, "worktree", "remove", "--force", str(wt))


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--repo", type=Path, default=HERE / "workdir" / "perfradar-demo")
    ap.add_argument("--out", type=Path, default=HERE / "workdir" / "history.csv")
    ap.add_argument("--upto", type=int, default=None)
    ap.add_argument("--rounds", type=int, default=30)
    a = ap.parse_args()
    revs = git(a.repo, "rev-list", "--reverse", "HEAD").splitlines()
    if a.upto:
        revs = revs[: a.upto]
    a.out.parent.mkdir(parents=True, exist_ok=True)
    with a.out.open("w", newline="") as f:
        w = csv.writer(f)
        w.writerow(["series", "revision", "timestamp", "value", "unit"])
        for i, rev in enumerate(revs):
            ts = git(a.repo, "show", "-s", "--format=%cI", rev)
            res = bench_commit(a.repo, rev, a.rounds)
            for name, v in sorted(res.items()):
                w.writerow([name, rev, ts, f"{v:.4f}", "us"])
            f.flush()
            vals = " ".join(f"{k}={v:.1f}" for k, v in sorted(res.items()))
            print(f"[{i + 1}/{len(revs)}] {rev[:10]} {vals}")
    print(f"history -> {a.out}")


if __name__ == "__main__":
    main()
