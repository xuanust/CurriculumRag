"""HybridRetriever：年级隔离的稠密向量 + BM25 稀疏混合检索与 RRF 融合器（§4.6）。

职责：
    在指定 `(major, grade)` 分区上执行稠密与稀疏双路召回，使用纯排名倒数融合（RRF）合并结果；
    支持单路故障自动降级（如向量接口异常时回退 `sparse_only`）以及已归一化课程编码的精确召回加权。

输入 / 输出：
    - 输入：DB 会话、查询文本、`major`/`grade`、`retrieval_mode`、`top_k` 及可选 `entity_codes`。
    - 输出：`RetrieveResult`（含按 `rrf_score` 降序排列的 `Candidate` 列表、实际生效模式及降级标记）。

上下游调用关系：
    - 上游依赖：`app.modules.retriever.index`、`app.providers.embed.EmbedProvider`。
    - 下游调用方：`app.core.pipeline`；`Candidate` 数据类被 `reranker.py`、`gatekeeper.py`、`generator/context_builder.py`、`verifier.py` 复用。
"""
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
    """当双路检索均失败或指定单路检索不可用时抛出。"""


@dataclass
class Candidate:
    """检索候选对象，同步保留稠密/稀疏各自排名与原始分数、RRF 融合分及重排分。"""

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
    """混合检索输出容器，记录生效检索模式与降级原因标签。"""

    candidates: list[Candidate] = field(default_factory=list)
    mode: str = "hybrid"  # hybrid | sparse_only | dense_only
    degraded: list[str] = field(default_factory=list)


class HybridRetriever:
    """通过 RRF 倒数排名融合 numpy 余弦相似度与原始 BM25Okapi 检索结果。"""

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

        # 1. 稠密向量检索通道（hybrid 模式下失败时记 sparse_only 降级，不中断问答链路）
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

        # 2. BM25 稀疏检索通道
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

        # 3. RRF 纯排名融合：score = sum(1 / (rrf_k + rank))。
        #    故意只使用名次而不对稠密余弦分与 BM25 分数做量纲混合，同时把原始 bm25_raw_score 单独保留给门控判断。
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

        # 精确课程码召回增强：若问句已由 CourseNormalizer 命中标准课程编码，
        # 为分区内同编码切片注入 +0.02 偏置，保证目标课程行即便字面表述简短也能进入融合池。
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
