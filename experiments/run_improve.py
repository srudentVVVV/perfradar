"""Detector improvements (IMPROVEMENT_PLAN.md).

Usage:
  python experiments/run_improve.py cv       # X1-X3: inner CV on the E1 training half only
  python experiments/run_improve.py final    # X5: one run on the frozen E1 test half
"""

from __future__ import annotations

import argparse
import logging

from perfradar.exp import improve
from perfradar.storage import db


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("step", choices=["cv", "final"])
    ap.add_argument("--variants", default="")
    ap.add_argument("--n-configs", type=int, default=improve.N_CONFIGS)
    a = ap.parse_args()
    logging.basicConfig(level=logging.WARNING)
    conn = db.connect()
    if a.step == "cv":
        vs = [v for v in a.variants.split(",") if v] or None
        improve.run_cv(conn, vs, a.n_configs)
    else:
        improve.run_final(conn)


if __name__ == "__main__":
    main()
