"""Reranker module with auto-normalization preserving [0, 1] scores (§4.7)."""
from __future__ import annotations

import math
import re
from dataclasses import dataclass, field

from app.core.config import Settings, get_settings
from app.core.logging import get_logger
from app.modules.retriever.retriever import Candidate
from app.providers.base import ProviderError
from app.providers.rerank import RerankProvider

logger = get_logger(__name__)

_CREDIT_SUMMARY_QUERY_RE = re.compile(
    r"(要求多少学分|分别要求|学分要求|总学分|学分比例)"
)


def _is_summary_candidate(c: Candidate) -> bool:
    return c.course_code is None and (
        "学分比例" in (c.path or "") or "基本信息及学分要求" in (c.path or "")
    )


def _retain_essential_candidates(
    top: list[Candidate],
    all_candidates: list[Candidate],
    query: str,
    required_course_codes: list[str] | None,
) -> list[Candidate]:
    """Ensure required course codes and credit-summary table rows survive top_n truncation."""
    if not top:
        return top
    out = list(top)
    protected_indices: set[int] = set()

    req_codes = [c for c in (required_course_codes or []) if c]
    if req_codes:
        req_set = set(req_codes)
        # Mark already-present required courses as protected (keep first match per code)
        seen_codes: set[str] = set()
        for idx, cand in enumerate(out):
            if cand.course_code in req_set and cand.course_code not in seen_codes:
                protected_indices.add(idx)
                seen_codes.add(cand.course_code)

        for code in req_codes:
            if code in seen_codes:
                continue
            matches = [c for c in all_candidates if c.course_code == code]
            if not matches:
                continue
            matches.sort(
                key=lambda x: (
                    x.rerank_score if x.rerank_score is not None else -1.0,
                    x.rrf_score,
                ),
                reverse=True,
            )
            best = matches[0]
            # Replace the last unprotected slot
            replace_idx = next(
                (i for i in range(len(out) - 1, -1, -1) if i not in protected_indices),
                None,
            )
            if replace_idx is not None:
                out[replace_idx] = best
                protected_indices.add(replace_idx)
                seen_codes.add(code)
    elif _CREDIT_SUMMARY_QUERY_RE.search(query or ""):
        module_kws = [
            kw
            for kw in (
                "专业核心",
                "专业基础",
                "专业选修",
                "专业平台",
                "个性选修",
                "通识教育",
                "通识",
                "公共基础",
                "创新创业",
                "实践",
                "学位学分",
                "总学分",
            )
            if kw in (query or "")
        ]
        for bracket_txt in re.findall(r"「([^」]{2,20})」", query or ""):
            stem = re.sub(r"[（(][^）)]*[）)]", "", bracket_txt).strip()
            stem = re.sub(r"课程$", "课", stem)
            if len(stem) >= 2 and stem not in module_kws:
                module_kws.append(stem)

        def _kw_hits(cand: Candidate) -> int:
            if not module_kws:
                return 0
            txt = cand.text or ""
            return sum(1 for kw in module_kws if kw in txt)

        summary_pool = [c for c in all_candidates if _is_summary_candidate(c)]
        summary_pool.sort(
            key=lambda x: (
                _kw_hits(x),
                x.rerank_score if x.rerank_score is not None else -1.0,
                x.rrf_score,
            ),
            reverse=True,
        )
        if summary_pool:
            priority = summary_pool[:3]
            priority_ids = {c.chunk_id for c in priority}
            rest = [c for c in out if c.chunk_id not in priority_ids]
            out = (priority + rest)[: len(out)]

    return out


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
        required_course_codes: list[str] | None = None,
    ) -> RerankResult:
        n = top_n or self.settings.rerank_top_n
        if not candidates:
            return RerankResult(candidates=[], used_rerank=False)

        pool = candidates[: self.settings.fused_top_k]
        if not enabled or not self.provider.available:
            retained = _retain_essential_candidates(
                pool[:n], candidates, query, required_course_codes
            )
            return RerankResult(
                candidates=retained,
                used_rerank=False,
                degraded=["no_rerank"] if enabled else [],
            )

        docs = [c.text for c in pool]
        try:
            ranked_pairs = await self.provider.rerank(query, docs, top_n=n)
            if not ranked_pairs:
                retained = _retain_essential_candidates(
                    pool[:n], candidates, query, required_course_codes
                )
                return RerankResult(
                    candidates=retained,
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
            retained = _retain_essential_candidates(
                out[:n], candidates, query, required_course_codes
            )
            return RerankResult(candidates=retained, used_rerank=True, degraded=[])
        except ProviderError as exc:
            logger.warning("Rerank failed, falling back to RRF order: %s", exc.message)
            retained = _retain_essential_candidates(
                pool[:n], candidates, query, required_course_codes
            )
            return RerankResult(
                candidates=retained,
                used_rerank=False,
                degraded=["no_rerank"],
            )
