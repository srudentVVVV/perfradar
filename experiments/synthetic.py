"""Generate synthetic series and dump them to CSV (plan §6.1).

Usage: python experiments/synthetic.py --n-series 200 --seed 42 --out data/synthetic.csv
"""

from __future__ import annotations

import argparse
import csv
import json
from pathlib import Path

from perfradar.ingest.synthetic import generate


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--n-series", type=int, default=200)
    ap.add_argument("--seed", type=int, default=42)
    ap.add_argument("--out", type=Path, default=Path("data/synthetic.csv"))
    a = ap.parse_args()
    a.out.parent.mkdir(parents=True, exist_ok=True)
    series = generate(a.n_series, a.seed)
    with a.out.open("w", newline="") as f:
        w = csv.writer(f)
        w.writerow(["series", "revision", "timestamp", "value"])
        for s in series:
            for i, v in enumerate(s.values):
                w.writerow([s.id, f"r{i}", "", f"{v:.6f}"])
    truth = {s.id: {"change_points": s.change_points, "shifts": s.shifts} for s in series}
    a.out.with_suffix(".truth.json").write_text(json.dumps(truth, indent=1))
    print(f"{len(series)} series -> {a.out}")


if __name__ == "__main__":
    main()
