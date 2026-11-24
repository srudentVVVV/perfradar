"""E1-E3: detection experiments (plan §10). Results go to experiments/results/.

Usage:
  python experiments/run_detection.py               # E1 (+E3) and E2
  python experiments/run_detection.py --only e2
  python experiments/run_detection.py --methods robust_cusum,perfherder
"""

from __future__ import annotations

import argparse
import logging

from perfradar.exp import detection
from perfradar.storage import db


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--seed", type=int, default=42)
    ap.add_argument("--split", type=float, default=0.5)
    ap.add_argument("--methods", default="")
    ap.add_argument("--only", choices=["e1", "e2"], default=None)
    ap.add_argument("--db", default=None)
    a = ap.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(message)s")
    if a.only in (None, "e1"):
        conn = db.connect(a.db)
        names = [m for m in a.methods.split(",") if m] or None
        res = detection.run_e1(conn, a.seed, a.split, names, progress=print)
        for r in res["rows"]:
            print(f"{r['method']:15s} F1={r['f1']:.3f} P={r['precision']:.3f} R={r['recall']:.3f}")
    if a.only in (None, "e2"):
        detection.run_e2(seed=a.seed)
        print("E2 done")


if __name__ == "__main__":
    main()
