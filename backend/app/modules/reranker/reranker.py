"""Reranker module with auto-normalization preserving [0, 1] scores (§4.7)."""
from __future__ import annotations

import math
from dataclasses import dataclass, field

from app.core.config import Settings, get_settings
from app.core.logging import get_logger
from app.modules.retriever.retriever import Candidate
from app.providers.base import ProviderError
from app.providers.rerank import RerankProvider

logger = get_logger(__name__)


def _sigmoid(x: float) -> float:
    if x >= 0:
        return 1.0 / (1.0 + math.exp(-x))
    z = math.exp(x)
    return z / (1.0 + z)


def normalize_rerank_scores(scores: list[float], mode: str = "auto") -> list[float]:
    """Normalize rerank scores.

    In 'auto' mode, scores already bounded in [0, 1] (such as DashScope gte-rerank-v2)
    are kept unchanged so 0.0 is NOT inflated to sigmoid(0.0) = 0.5.
    """
    if not scores:
        return []
    if mode == "none":
        return list(scores)
    if mode == "auto" and all(0.0 <= s <= 1.0 for s in scores):
        return list(scores)
    return [_sigmoid(s) for s in scores]


@dataclass
class RerankResult:
    candidates: list[Candidate] = field(default_factory=list)
    used_rerank: bool = True
    degraded: list[str] = field(default_factory=list)


class Reranker:
    """Re-ranks RRF candidates using RerankProvider with fallback to RRF order."""

    def __init__(
        self,
        provider: RerankProvider | None = None,
        settings: Settings | None = None,
    ) -> None:
        self.settings = settings or get_settings()
        self.provider = provider or RerankProvider(self.settings)

    async def rerank(
        self,
        query: str,
        candidates: list[Candidate],
        *,
        top_n: int | None = None,
        enabled: bool = True,
    ) -> RerankResult:
        n = top_n or self.settings.rerank_top_n
        if not candidates:
            return RerankResult(candidates=[], used_rerank=False)

        pool = candidates[: self.settings.fused_top_k]
        if not enabled or not self.provider.available:
            return RerankResult(
                candidates=pool[:n],
                used_rerank=False,
                degraded=["no_rerank"] if enabled else [],
            )

        docs = [c.text for c in pool]
        try:
            ranked_pairs = await self.provider.rerank(query, docs, top_n=n)
            if not ranked_pairs:
                return RerankResult(
                    candidates=pool[:n],
                    used_rerank=False,
                    degraded=["no_rerank"],
                )
            raw_scores = [sc for _, sc in ranked_pairs]
            norm_scores = normalize_rerank_scores(raw_scores, mode="auto")
            out: list[Candidate] = []
            for (idx, _raw), nsc in zip(ranked_pairs, norm_scores):
                if 0 <= idx < len(pool):
                    cand = pool[idx]
                    cand.rerank_score = round(float(nsc), 6)
                    out.append(cand)
            return RerankResult(candidates=out[:n], used_rerank=True, degraded=[])
        except ProviderError as exc:
            logger.warning("Rerank failed, falling back to RRF order: %s", exc.message)
            return RerankResult(
                candidates=pool[:n],
                used_rerank=False,
                degraded=["no_rerank"],
            )
