"""RiskRanker: R(c) = w1*T + w2*F + w3*H + w4*D (plan §4.2)."""

from __future__ import annotations

import logging
from collections.abc import Sequence

import numpy as np

from perfradar.config import RankerConfig
from perfradar.core.features import FEATURES, FeatureExtractor, RankingContext
from perfradar.models import RankedCommit

log = logging.getLogger(__name__)


class RiskRanker:
    def __init__(self, cfg: RankerConfig | None = None, weights: dict[str, float] | None = None):
        self.cfg = cfg or RankerConfig()
        self.extractor = FeatureExtractor(self.cfg)
        w = dict(weights or self.cfg.weights)
        self.weights = {k: float(w.get(k, 0.0)) for k in FEATURES}
        self.fit_info: dict = {}

    def features(self, ctx: RankingContext) -> list[dict[str, float]]:
        return [self.extractor.extract(c, ctx) for c in ctx.candidates]

    def score(self, feats: dict[str, float]) -> float:
        return sum(self.weights[k] * feats[k] for k in FEATURES)

    def rank(self, ctx: RankingContext) -> list[RankedCommit]:
        feats = self.features(ctx)
        order = sorted(
            range(len(ctx.candidates)),
            # deterministic tie-break: closer to tau first, then later commit, then hash
            key=lambda i: (
                -round(self.score(feats[i]), 12),
                -feats[i]["T"],
                -(ctx.candidates[i].timestamp.timestamp() if ctx.candidates[i].timestamp else 0),
                ctx.candidates[i].hash,
            ),
        )
        return [
            RankedCommit(
                commit=ctx.candidates[i],
                score=float(self.score(feats[i])),
                components={k: float(feats[i][k]) for k in FEATURES},
                rank=r + 1,
            )
            for r, i in enumerate(order)
        ]

    def fit(
        self,
        samples: Sequence[tuple[RankingContext, set[str]]],
        drop: Sequence[str] = (),
    ) -> dict[str, float]:
        """Learn weights from alerts with known culprits.

        Each candidate gives a (features, label) pair; LogisticRegression with balanced classes;
        negative coefficients are set to zero (a feature may only increase risk) and the rest
        normalised to sum 1. Features in ``drop`` are fixed to weight 0 (ablation).
        """
        from sklearn.linear_model import LogisticRegression

        X, y = [], []
        for ctx, culprits in samples:
            for c, f in zip(ctx.candidates, self.features(ctx), strict=True):
                X.append([f[k] for k in FEATURES])
                y.append(1 if c.hash in culprits else 0)
        if len(set(y)) < 2:
            log.warning("fit: need both classes, keeping weights %s", self.weights)
            return self.weights
        Xa = np.asarray(X)
        keep = [i for i, k in enumerate(FEATURES) if k not in drop]
        model = LogisticRegression(class_weight="balanced", max_iter=1000)
        model.fit(Xa[:, keep], np.asarray(y))
        coef = np.zeros(len(FEATURES))
        coef[keep] = model.coef_[0]
        raw = dict(zip(FEATURES, coef.tolist(), strict=True))
        pos = np.clip(coef, 0, None)
        if pos.sum() <= 0:
            log.warning("fit: all coefficients <= 0, keeping weights")
            return self.weights
        w = pos / pos.sum()
        self.weights = dict(zip(FEATURES, w.tolist(), strict=True))
        self.fit_info = {
            "raw_coef": raw,
            "zeroed": [k for k, v in raw.items() if v < 0],
            "n_pairs": len(y),
            "n_pos": int(sum(y)),
        }
        return self.weights
