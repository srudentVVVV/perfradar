"""External validation on MongoDB (MONGODB_PLAN.md).

Usage:
  python experiments/run_mongodb.py transfer   # M4: Mozilla parameters, no tuning
  python experiments/run_mongodb.py within     # M5: tuning on half of a MongoDB sample
"""

from __future__ import annotations

import argparse
import logging

from perfradar.exp import mongodb


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("step", choices=["transfer", "within"])
    a = ap.parse_args()
    logging.basicConfig(level=logging.WARNING)
    if a.step == "transfer":
        mongodb.run_transfer()
    else:
        mongodb.run_within()


if __name__ == "__main__":
    main()
