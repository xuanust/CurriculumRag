"""HybridRetriever: grade-isolated dense + BM25 + RRF fusion (§4.6)."""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from sqlalchemy.orm import Session

from app.core.config import Settings, get_settings
from app.core.logging import get_logger
from app.modules.retriever.index import ChunkMeta, IndexManager, get_index_manager
from app.providers.base import ProviderError
from app.providers.embed import EmbedProvider

logger = get_logger(__name__)


class RetrieveUnavailableError(Exception):
    """Raised when both dense and sparse retrieval paths fail."""


@dataclass
class Candidate:
    chunk_id: int
    block_id: int
    chunk_type: str
    text: str
    structured_json: dict[str, Any] | None
    major: str
    grade: int
    doc_code: str
    doc_title: str
    page_no: int
    row_no: int | None
    table_no: str | None
    course_code: str | None
    module_code: str | None
    has_inherited: int
    is_subtotal: int
    path: str
    heading: str
    char_start: int | None
    char_end: int | None
    dense_rank: int | None = None
    sparse_rank: int | None = None
    dense_score: float = 0.0
    bm25_raw_score: float = 0.0
    rrf_score: float = 0.0
    rerank_score: float | None = None
    source: str = "both"  # dense | sparse | both


@dataclass
class RetrieveResult:
    candidates: list[Candidate] = field(default_factory=list)
    mode: str = "hybrid"  # hybrid | sparse_only | dense_only
    degraded: list[str] = field(default_factory=list)


class HybridRetriever:
    """Combines numpy cosine similarity and raw BM25Okapi via RRF."""

    def __init__(
        self,
        embed_provider: EmbedProvider | None = None,
        index_manager: IndexManager | None = None,
        settings: Settings | None = None,
    ) -> None:
        self.settings = settings or get_settings()
        self.embed_provider = embed_provider or EmbedProvider(self.settings)
        self.index_manager = index_manager or get_index_manager()

    async def retrieve(
        self,
        db: Session,
        query: str,
        *,
        major: str,
        grade: int | None,
        include_unanswerable: bool = False,
        retrieval_mode: str = "hybrid",  # hybrid | dense_only | sparse_only
        top_k: int | None = None,
        entity_codes: list[str] | None = None,
        index_manager_override: Any | None = None,
    ) -> RetrieveResult:
        idx_mgr = index_manager_override or self.index_manager
        part = idx_mgr.get_partition(
            db, major, grade, include_unanswerable=include_unanswerable
        )
        if not part.chunks:
            return RetrieveResult(candidates=[], mode=retrieval_mode, degraded=[])

        fused_k = top_k or self.settings.fused_top_k
        degraded: list[str] = []
        dense_hits: list[tuple[ChunkMeta, float]] = []
        sparse_hits: list[tuple[ChunkMeta, float]] = []
        dense_failed = False
        sparse_failed = False

        # 1. Dense channel
        if retrieval_mode in ("hybrid", "dense_only"):
            if part.matrix is None or not self.embed_provider.available:
                dense_failed = True
                if retrieval_mode == "hybrid":
                    degraded.append("sparse_only")
            else:
                try:
                    qvec = await self.embed_provider.embed_query(query)
                    dense_hits = idx_mgr.search_dense(
                        part, qvec, top_k=self.settings.top_k_dense
                    )
                except ProviderError as exc:
                    logger.warning("Dense retrieval failed: %s", exc.message)
                    dense_failed = True
                    if retrieval_mode == "hybrid":
                        degraded.append("sparse_only")

        # 2. Sparse channel
        if retrieval_mode in ("hybrid", "sparse_only"):
            try:
                sparse_hits = idx_mgr.search_sparse(
                    db, part, query, top_k=self.settings.top_k_sparse
                )
            except Exception as exc:
                logger.warning("Sparse retrieval failed: %s", exc)
                sparse_failed = True

        if retrieval_mode == "hybrid" and dense_failed and sparse_failed:
            raise RetrieveUnavailableError("Dense and sparse channels both failed")
        if retrieval_mode == "dense_only" and dense_failed:
            raise RetrieveUnavailableError("Dense channel unavailable")
        if retrieval_mode == "sparse_only" and sparse_failed:
            raise RetrieveUnavailableError("Sparse channel unavailable")

        # 3. RRF Fusion (rank-only, preserving raw BM25 score separately)
        rrf_k = self.settings.rrf_k
        by_id: dict[int, Candidate] = {}

        def _ensure(m: ChunkMeta) -> Candidate:
            if m.chunk_id not in by_id:
                by_id[m.chunk_id] = Candidate(
                    chunk_id=m.chunk_id,
                    block_id=m.block_id,
                    chunk_type=m.chunk_type,
                    text=m.text,
                    structured_json=m.structured_json,
                    major=m.major,
                    grade=m.grade,
                    doc_code=m.doc_code,
                    doc_title=m.doc_title,
                    page_no=m.page_no,
                    row_no=m.row_no,
                    table_no=m.table_no,
                    course_code=m.course_code,
                    module_code=m.module_code,
                    has_inherited=m.has_inherited,
                    is_subtotal=m.is_subtotal,
                    path=m.path,
                    heading=m.heading,
                    char_start=m.char_start,
                    char_end=m.char_end,
                )
            return by_id[m.chunk_id]

        for rank, (m, dscore) in enumerate(dense_hits, start=1):
            c = _ensure(m)
            c.dense_rank = rank
            c.dense_score = dscore
            c.rrf_score += 1.0 / (rrf_k + rank)

        for rank, (m, bscore) in enumerate(sparse_hits, start=1):
            c = _ensure(m)
            c.sparse_rank = rank
            c.bm25_raw_score = bscore
            c.rrf_score += 1.0 / (rrf_k + rank)

        # Optional exact course_code boost in SQL/partition for normalized entities
        if entity_codes:
            code_set = set(entity_codes)
            for m in part.chunks:
                if m.course_code and m.course_code in code_set:
                    c = _ensure(m)
                    c.rrf_score += 0.02

        for c in by_id.values():
            if c.dense_rank is not None and c.sparse_rank is not None:
                c.source = "both"
            elif c.dense_rank is not None:
                c.source = "dense"
            else:
                c.source = "sparse"

        ranked = sorted(by_id.values(), key=lambda x: x.rrf_score, reverse=True)
        effective_mode = (
            "sparse_only"
            if ("sparse_only" in degraded or retrieval_mode == "sparse_only")
            else retrieval_mode
        )
        return RetrieveResult(
            candidates=ranked[:fused_k],
            mode=effective_mode,
            degraded=degraded,
        )
