"""Baseline orderings of candidate commits (plan §5.2). Each returns hashes, best first."""

from __future__ import annotations

import numpy as np

from perfradar.core.features import FeatureExtractor, RankingContext, size_score


def _ts(c) -> float:
    return c.timestamp.timestamp() if c.timestamp else 0.0


def last_commit(ctx: RankingContext) -> list[str]:
    """Latest commit in the window first (ties: later position, then input order reversed)."""
    idx = list(range(len(ctx.candidates)))
    idx.sort(
        key=lambda i: (_ts(ctx.candidates[i]), ctx.positions.get(ctx.candidates[i].hash, 0), i),
        reverse=True,
    )
    return [ctx.candidates[i].hash for i in idx]


def only_t(ctx: RankingContext, extractor: FeatureExtractor | None = None) -> list[str]:
    ex = extractor or FeatureExtractor()
    idx = sorted(
        range(len(ctx.candidates)),
        key=lambda i: (-ex.temporal(ctx.candidates[i], ctx), -_ts(ctx.candidates[i]), i),
    )
    return [ctx.candidates[i].hash for i in idx]


def only_size(ctx: RankingContext) -> list[str]:
    idx = sorted(range(len(ctx.candidates)), key=lambda i: (-size_score(ctx.candidates[i]), i))
    return [ctx.candidates[i].hash for i in idx]


def random_rank_stats(n: int, k_culprit_positions: int = 1, perms: int = 100, seed: int = 42):
    """Expected (top1, top3, top5, reciprocal rank) of a random order over ``n`` candidates
    with ``k_culprit_positions`` culprits, estimated from ``perms`` seeded permutations."""
    if n == 0 or k_culprit_positions == 0:
        return 0.0, 0.0, 0.0, 0.0
    rng = np.random.default_rng(seed)
    tops = np.zeros(3)
    rr = 0.0
    for _ in range(perms):
        perm = rng.permutation(n)
        best = int(np.min(np.nonzero(perm < k_culprit_positions)[0])) + 1
        tops += [best <= 1, best <= 3, best <= 5]
        rr += 1.0 / best
    return tops[0] / perms, tops[1] / perms, tops[2] / perms, rr / perms
