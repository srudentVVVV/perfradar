"""E4-E5: commit ranking vs baselines + ablation (plan §10). Results -> experiments/results/.

Usage:
  python experiments/run_ranking.py                 # Mozilla (cached in data/)
  python experiments/run_ranking.py --dataset demo  # demo repository (demo/workdir)
"""

from __future__ import annotations

import argparse
import logging

from perfradar.exp import ranking
from perfradar.storage import db


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--dataset", choices=["mozilla", "demo"], default="mozilla")
    ap.add_argument("--db", default=None)
    ap.add_argument("--delta-before", type=int, default=2, help="candidate window (R1)")
    a = ap.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(message)s")
    res = ranking.run_e4(
        db.connect(a.db), dataset=a.dataset, progress=print, delta_before=a.delta_before
    )
    m = res["meta"]
    print(f"cases={m['n_cases']} with culprit={m['n_with_culprit']}")
    print(f"test cases with culprit={m['n_test_with_culprit']}")
    for r in res["rows"]:
        print(f"{r['method']:14s} top1={r['top1']:.3f} top3={r['top3']:.3f} mrr={r['mrr']:.3f}")
    for r in res["ablation"]:
        print(f"{r['variant']:14s} top3={r['top3']:.3f} mrr={r['mrr']:.3f}")


if __name__ == "__main__":
    main()
