"""按专业/年级分区的内存 numpy 稠密向量矩阵与 jieba + BM25 稀疏索引（§3.6）。

职责：
    从数据库加载已定稿（`final`）切片，构建并缓存按 `(major, grade, include_unanswerable)`
    隔离的内存向量矩阵与 BM25Okapi 索引（含磁盘 pickle 缓存与语料指纹失效检测）；
    另提供 `FixedLengthIndexStore` 维护 512-token 平铺切片基线索引供消融评测使用。

输入 / 输出：
    - 输入：SQLAlchemy 会话、`major`/`grade` 过滤条件及查询向量/文本。
    - 输出：`PartitionIndex` 索引分片，以及稠密/稀疏检索的 `(ChunkMeta, score)` Top-K 列表。

上下游调用关系：
    - 上游依赖：`app.core.config`、`app.db.models`、`jieba`、`rank_bm25`、`numpy`（`FixedLengthIndexStore` 按需调用 `chunker`/`parser`）。
    - 下游调用方：`retriever.py`、`app.api.deps`、`app.core.pipeline`、`app.modules.admin.service`、`app.modules.eval.service`；
      `tokenize_for_bm25` 被 `app.modules.verifier.verifier` 复用。
"""
from __future__ import annotations

import hashlib
import json
import pickle
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import jieba
import numpy as np
from rank_bm25 import BM25Okapi
from sqlalchemy import func
from sqlalchemy.orm import Session

from app.core.config import Settings, get_settings
from app.db.models import Block, Chunk, Course, CourseAlias, Document, Module

_STOPWORDS = {
    "的",
    "了",
    "和",
    "与",
    "及",
    "或",
    "在",
    "是",
    "有",
    "为",
    "等",
    "中",
    "对",
    "于",
    "按",
    "请问",
    "多少",
    "什么",
    "是否",
    "可以",
    "怎么",
    "如何",
    "哪些",
    "这个",
    "那个",
    "这门",
    "那门",
    "未标注",
    "｜",
    "：",
    "；",
    "。",
    "，",
    "、",
    "【",
    "】",
    "（",
    "）",
    "(",
    ")",
}

_PUNCT_RE = re.compile(r"^[\s\W_]+$")


@dataclass
class ChunkMeta:
    """检索命中后随候选传递的轻量切片元数据快照（免回表查询）。"""

    chunk_id: int
    block_id: int
    document_id: int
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


@dataclass
class PartitionIndex:
    """单个 `(major, grade, include_unanswerable)` 隔离分区的稠密+稀疏索引容器。"""

    major: str
    grade: int
    include_unanswerable: bool
    fingerprint: str
    chunks: list[ChunkMeta]
    id_to_pos: dict[int, int]
    dense_pos: list[int]  # positions into `chunks` matching rows in `matrix`
    matrix: np.ndarray | None  # shape (M, dim), float32 L2-normalized
    bm25: BM25Okapi | None
    tokenized_corpus: list[list[str]]


def compute_corpus_hash(db: Session, major: str | None = None) -> str:
    """基于切片总数、最大 ID 与最新更新时间生成稳定的语料指纹，用于缓存失效判定。"""
    q = db.query(
        func.count(Chunk.id),
        func.coalesce(func.max(Chunk.id), 0),
        func.coalesce(func.max(Chunk.updated_at), ""),
    ).join(Document, Chunk.document_id == Document.id)
    if major:
        q = q.filter(Chunk.major == major)
    cnt, max_id, max_upd = q.one()
    raw = f"{major or '*'}:{cnt}:{max_id}:{max_upd}"
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:16]


def tokenize_for_bm25(text: str) -> list[str]:
    """使用 jieba 搜索引擎模式分词（分区课程词表已在 `_load_custom_terms` 中一次性注册）。"""
    tokens: list[str] = []
    for tok in jieba.cut_for_search(text):
        t = tok.strip()
        if not t or t in _STOPWORDS or _PUNCT_RE.match(t):
            continue
        tokens.append(t.lower())
    return tokens


class IndexManager:
    """进程级索引分区缓存管理器，键为 `(major, grade, include_unanswerable)`。"""

    def __init__(self, settings: Settings | None = None) -> None:
        self.settings = settings or get_settings()
        self._partitions: dict[tuple[str, int, bool], PartitionIndex] = {}
        self._custom_terms_cache: dict[tuple[str, int], set[str]] = {}

    def invalidate(
        self, major: str | None = None, grade: int | None = None
    ) -> None:
        if major is None and grade is None:
            self._partitions.clear()
            self._custom_terms_cache.clear()
            return
        keys = [
            k
            for k in self._partitions
            if (major is None or k[0] == major) and (grade is None or k[1] == grade)
        ]
        for k in keys:
            self._partitions.pop(k, None)
        tkeys = [
            k
            for k in self._custom_terms_cache
            if (major is None or k[0] == major) and (grade is None or k[1] == grade)
        ]
        for k in tkeys:
            self._custom_terms_cache.pop(k, None)

    def _partition_fingerprint(
        self, db: Session, major: str, grade: int | None, include_unanswerable: bool
    ) -> str:
        q = (
            db.query(
                func.count(Chunk.id),
                func.coalesce(func.max(Chunk.id), 0),
                func.coalesce(func.max(Chunk.updated_at), ""),
            )
            .join(Document, Chunk.document_id == Document.id)
            .filter(
                Chunk.major == major,
                Document.revision_status == "final",
            )
        )
        if grade is not None:
            q = q.filter(Chunk.grade == grade)
        if not include_unanswerable:
            q = q.filter(Document.is_answerable == 1)
        cnt, max_id, max_upd = q.one()
        g_tag = str(grade) if grade is not None else "ALL"
        return f"{major}:{g_tag}:{int(include_unanswerable)}:{cnt}:{max_id}:{max_upd}"

    def _load_custom_terms(self, db: Session, major: str, grade: int | None) -> set[str]:
        cache_g = grade if grade is not None else 0
        key = (major, cache_g)
        if key in self._custom_terms_cache:
            return self._custom_terms_cache[key]
        terms: set[str] = set()
        q_course = db.query(Course).filter(Course.major == major)
        if grade is not None:
            q_course = q_course.filter(Course.grade == grade)
        for c in q_course.all():
            if c.course_name_std:
                terms.add(c.course_name_std)
            if c.course_code:
                terms.add(c.course_code)
        q_alias = (
            db.query(CourseAlias)
            .join(Course, CourseAlias.course_id == Course.id)
            .filter(Course.major == major)
        )
        if grade is not None:
            q_alias = q_alias.filter(Course.grade == grade)
        for al in q_alias.all():
            if al.alias:
                terms.add(al.alias)
        q_mod = db.query(Module).filter(Module.major == major)
        if grade is not None:
            q_mod = q_mod.filter(Module.grade == grade)
        for m in q_mod.all():
            if m.module_name:
                terms.add(m.module_name)
        for t in terms:
            if len(t) >= 2 and jieba.dt.FREQ.get(t) != 50000:
                jieba.add_word(t, freq=50000)
        self._custom_terms_cache[key] = terms
        return terms

    def _pkl_path(self, major: str, grade: int | None, include_unanswerable: bool, fp: str) -> Path:
        major_h = hashlib.md5(major.encode("utf-8")).hexdigest()[:6]
        fp_h = hashlib.md5(f"v2:{fp}".encode("utf-8")).hexdigest()[:10]
        g_tag = str(grade) if grade is not None else "ALL"
        return self.settings.data_path / f"bm25_{major_h}_{g_tag}_{int(include_unanswerable)}_{fp_h}.pkl"

    def get_partition(
        self,
        db: Session,
        major: str,
        grade: int | None,
        *,
        include_unanswerable: bool = False,
        force_rebuild: bool = False,
    ) -> PartitionIndex:
        """获取或按指纹重建指定 `(major, grade)` 的稠密矩阵与 BM25 索引分区。"""
        cache_g = grade if grade is not None else 0
        key = (major, cache_g, include_unanswerable)
        fp = self._partition_fingerprint(db, major, grade, include_unanswerable)
        cached = self._partitions.get(key)
        if not force_rebuild and cached is not None and cached.fingerprint == fp:
            return cached

        # 联合加载已定稿切片及其所属文档标题、父块路径与字符偏移
        q = (
            db.query(Chunk, Document.title, Block.path, Block.heading, Block.char_start, Block.char_end)
            .join(Document, Chunk.document_id == Document.id)
            .join(Block, Chunk.block_id == Block.id)
            .filter(
                Chunk.major == major,
                Document.revision_status == "final",
            )
        )
        if grade is not None:
            q = q.filter(Chunk.grade == grade)
        if not include_unanswerable:
            q = q.filter(Document.is_answerable == 1)
        rows = q.order_by(Chunk.id.asc()).all()

        chunks_meta: list[ChunkMeta] = []
        id_to_pos: dict[int, int] = {}
        dense_pos: list[int] = []
        dense_vecs: list[np.ndarray] = []

        for ch, doc_title, b_path, b_heading, c_start, c_end in rows:
            if len((ch.text or "").strip()) < self.settings.min_text_len:
                continue
            sjson = None
            if ch.structured_json:
                try:
                    sjson = json.loads(ch.structured_json)
                except json.JSONDecodeError:
                    sjson = None
            pos = len(chunks_meta)
            meta = ChunkMeta(
                chunk_id=ch.id,
                block_id=ch.block_id,
                document_id=ch.document_id,
                chunk_type=ch.chunk_type,
                text=ch.text,
                structured_json=sjson,
                major=ch.major,
                grade=ch.grade,
                doc_code=ch.doc_code,
                doc_title=doc_title,
                page_no=ch.page_no,
                row_no=ch.row_no,
                table_no=ch.table_no,
                course_code=ch.course_code,
                module_code=ch.module_code,
                has_inherited=ch.has_inherited,
                is_subtotal=ch.is_subtotal,
                path=b_path,
                heading=b_heading or "",
                char_start=c_start,
                char_end=c_end,
            )
            chunks_meta.append(meta)
            id_to_pos[ch.id] = pos
            if ch.embedding and ch.embed_status == "done" and len(ch.embedding) % 4 == 0:
                vec = np.frombuffer(ch.embedding, dtype=np.float32)
                if np.isfinite(vec).all():
                    dense_pos.append(pos)
                    dense_vecs.append(vec)

        # 仅当全部向量维度一致时才堆叠成二维 float32 矩阵，避免混入不同 Embedding 模型产出的向量
        matrix: np.ndarray | None = None
        if dense_vecs:
            sizes = {v.size for v in dense_vecs}
            dim = next(iter(sizes)) if len(sizes) == 1 else self.settings.embed_dim
            compatible = [(pos, v) for pos, v in zip(dense_pos, dense_vecs) if v.size == dim]
            dense_pos = [pos for pos, _ in compatible]
            if compatible:
                matrix = np.vstack([v for _, v in compatible])

        self._load_custom_terms(db, major, grade)
        pkl_file = self._pkl_path(major, grade, include_unanswerable, fp)
        bm25: BM25Okapi | None = None
        tokenized_corpus: list[list[str]] = []

        if chunks_meta:
            loaded_from_disk = False
            if not force_rebuild and pkl_file.exists():
                try:
                    with pkl_file.open("rb") as f:
                        saved = pickle.load(f)
                    if saved.get("fp") == fp and len(saved.get("corpus", [])) == len(chunks_meta):
                        bm25 = saved["bm25"]
                        tokenized_corpus = saved["corpus"]
                        loaded_from_disk = True
                except Exception:
                    loaded_from_disk = False

            if not loaded_from_disk:
                tokenized_corpus = [
                    tokenize_for_bm25(m.text) or ["_empty_"]
                    for m in chunks_meta
                ]
                bm25 = BM25Okapi(tokenized_corpus)
                try:
                    pkl_file.parent.mkdir(parents=True, exist_ok=True)
                    # 清理同分区旧指纹对应的过期 BM25 pickle 缓存，防止磁盘膨胀
                    g_tag = str(grade) if grade is not None else "ALL"
                    prefix = f"bm25_{hashlib.md5(major.encode('utf-8')).hexdigest()[:6]}_{g_tag}_{int(include_unanswerable)}_"
                    for old in pkl_file.parent.glob(f"{prefix}*.pkl"):
                        if old != pkl_file:
                            old.unlink(missing_ok=True)
                    with pkl_file.open("wb") as f:
                        pickle.dump({"fp": fp, "bm25": bm25, "corpus": tokenized_corpus}, f)
                except Exception:
                    pass

        part = PartitionIndex(
            major=major,
            grade=cache_g,
            include_unanswerable=include_unanswerable,
            fingerprint=fp,
            chunks=chunks_meta,
            id_to_pos=id_to_pos,
            dense_pos=dense_pos,
            matrix=matrix,
            bm25=bm25,
            tokenized_corpus=tokenized_corpus,
        )
        self._partitions[key] = part
        return part

    def search_dense(
        self, part: PartitionIndex, query_vec: np.ndarray, top_k: int = 20
    ) -> list[tuple[ChunkMeta, float]]:
        """在 L2 归一化矩阵上以点积计算余弦相似度，并用 `argpartition` 抽取局部 Top-K。"""
        if part.matrix is None or len(part.dense_pos) == 0:
            return []
        q = np.asarray(query_vec, dtype=np.float32)
        if q.shape != (part.matrix.shape[1],) or not np.isfinite(q).all():
            return []
        scores = part.matrix @ q
        k = min(top_k, len(scores))
        if k <= 0:
            return []
        top_idx = np.argpartition(scores, -k)[-k:]
        top_idx = top_idx[np.argsort(scores[top_idx])[::-1]]
        return [(part.chunks[part.dense_pos[int(i)]], float(scores[int(i)])) for i in top_idx]

    def search_sparse(
        self, db: Session, part: PartitionIndex, query: str, top_k: int = 20
    ) -> list[tuple[ChunkMeta, float]]:
        """BM25 稀疏检索，严格返回未做最大值归一化的原始分数（便于下游门控保留绝对置信度）。"""
        if part.bm25 is None or not part.chunks:
            return []
        q_tokens = tokenize_for_bm25(query)
        if not q_tokens:
            return []
        raw_scores = np.asarray(part.bm25.get_scores(q_tokens), dtype=np.float64)
        # 对结构化数据行与条款块给予 1.1x 轻量偏置（不做 max 归一化，避免虚高拉平低相关查询）
        for i, m in enumerate(part.chunks):
            if m.chunk_type in ("table_row", "clause"):
                raw_scores[i] *= 1.1
        k = min(top_k, len(raw_scores))
        if k <= 0:
            return []
        top_idx = np.argpartition(raw_scores, -k)[-k:]
        top_idx = top_idx[np.argsort(raw_scores[top_idx])[::-1]]
        out: list[tuple[ChunkMeta, float]] = []
        for idx in top_idx:
            sc = float(raw_scores[int(idx)])
            if sc > 0.0:
                out.append((part.chunks[int(idx)], sc))
        return out

    def get_stats(self, db: Session) -> dict[str, Any]:
        total = db.query(func.count(Chunk.id)).scalar() or 0
        done = (
            db.query(func.count(Chunk.id))
            .filter(Chunk.embed_status == "done", Chunk.embedding.is_not(None))
            .scalar()
            or 0
        )
        return {
            "cached_partitions": len(self._partitions),
            "chunks_total": int(total),
            "chunks_embedded": int(done),
            "corpus_hash": compute_corpus_hash(db),
        }


_INDEX_MANAGER: IndexManager | None = None


def get_index_manager() -> IndexManager:
    global _INDEX_MANAGER
    settings = get_settings()
    if _INDEX_MANAGER is None or _INDEX_MANAGER.settings is not settings:
        _INDEX_MANAGER = IndexManager(settings)
    return _INDEX_MANAGER


class FixedLengthIndexStore:
    """缓存的 512-token 固定长度平铺索引，专供评测 A2/B2/C2 基线消融对比使用（负向合成 chunk_id 防止与数据库主键冲突）。"""

    def __init__(self, settings: Settings | None = None) -> None:
        self.settings = settings or get_settings()
        self._delegate = IndexManager(self.settings)
        self._chunks: list[ChunkMeta] = []
        self._vectors: list[np.ndarray | None] = []
        self._partitions: dict[tuple[str, int, bool], PartitionIndex] = {}
        self._corpus_hash: str = ""

    @staticmethod
    def _default_cache_path(settings: Settings) -> Path:
        return settings.data_path / "fixed_512_index.pkl"

    def _build_drafts(self, db: Session) -> tuple[list[ChunkMeta], list[str]]:
        from app.modules.chunker.chunker import Chunker
        from app.modules.parser.parser import BlockDraft

        chunker = Chunker(chunk_max_tokens=512, chunk_min_tokens=40)
        docs = (
            db.query(Document)
            .filter(Document.revision_status == "final")
            .order_by(Document.major.asc(), Document.grade.asc(), Document.id.asc())
            .all()
        )
        metas: list[ChunkMeta] = []
        texts: list[str] = []
        syn_id = -1
        for doc in docs:
            blocks = (
                db.query(Block)
                .filter(Block.document_id == doc.id)
                .order_by(Block.order_index.asc(), Block.id.asc())
                .all()
            )
            for blk in blocks:
                if not (blk.text_plain or "").strip():
                    continue
                draft = BlockDraft(
                    block_type=blk.block_type,
                    block_no=blk.block_no,
                    heading=blk.heading,
                    path=blk.path,
                    depth=blk.depth,
                    page_start=blk.page_start,
                    page_end=blk.page_end,
                    order_index=blk.order_index,
                    text_plain=blk.text_plain,
                    structured_json=None,
                    module_code=None,
                    char_start=blk.char_start,
                    char_end=blk.char_end,
                )
                for cd in chunker.chunk_block(
                    draft,
                    major=doc.major,
                    grade=doc.grade,
                    doc_code=doc.doc_code,
                    strategy="fixed_length",
                ):
                    if len((cd.text or "").strip()) < self.settings.min_text_len:
                        continue
                    metas.append(
                        ChunkMeta(
                            chunk_id=syn_id,
                            block_id=blk.id,
                            document_id=doc.id,
                            chunk_type="prose",
                            text=cd.text,
                            structured_json=None,
                            major=doc.major,
                            grade=doc.grade,
                            doc_code=doc.doc_code,
                            doc_title=doc.title,
                            page_no=cd.page_no,
                            row_no=None,
                            table_no=None,
                            course_code=None,
                            module_code=None,
                            has_inherited=0,
                            is_subtotal=0,
                            path=blk.path,
                            heading=blk.heading or "",
                            char_start=blk.char_start,
                            char_end=blk.char_end,
                        )
                    )
                    texts.append(cd.text)
                    syn_id -= 1
        return metas, texts

    async def ensure_built(
        self,
        db: Session,
        embed_provider: Any,
        *,
        cache_path: Path | None = None,
    ) -> int:
        cpath = cache_path or self._default_cache_path(self.settings)
        chash = compute_corpus_hash(db)
        if self._chunks and self._corpus_hash == chash:
            return len(self._chunks)

        if cpath.is_file():
            try:
                with cpath.open("rb") as f:
                    saved = pickle.load(f)
                if (
                    saved.get("corpus_hash") == chash
                    and len(saved.get("chunks", [])) == len(saved.get("vectors", []))
                    and len(saved.get("chunks", [])) > 0
                ):
                    self._corpus_hash = chash
                    self._chunks = saved["chunks"]
                    self._vectors = saved["vectors"]
                    self._partitions.clear()
                    return len(self._chunks)
            except Exception:
                pass

        metas, texts = self._build_drafts(db)
        vecs: list[np.ndarray | None] = [None] * len(texts)
        if texts and embed_provider is not None and getattr(embed_provider, "available", False):
            batch_size = max(1, int(self.settings.embed_batch_size))
            for start in range(0, len(texts), batch_size):
                batch_texts = texts[start : start + batch_size]
                batch_vecs = await embed_provider.embed(batch_texts, batch=batch_size)
                for offset, v in enumerate(batch_vecs):
                    arr = np.asarray(v, dtype=np.float32)
                    norm = float(np.linalg.norm(arr))
                    if norm > 0:
                        arr = arr / norm
                    vecs[start + offset] = arr

        self._corpus_hash = chash
        self._chunks = metas
        self._vectors = vecs
        self._partitions.clear()

        if metas:
            try:
                cpath.parent.mkdir(parents=True, exist_ok=True)
                with cpath.open("wb") as f:
                    pickle.dump(
                        {
                            "corpus_hash": chash,
                            "chunks": metas,
                            "vectors": vecs,
                        },
                        f,
                    )
            except Exception:
                pass
        return len(metas)

    def get_partition(
        self,
        db: Session,
        major: str,
        grade: int | None,
        *,
        include_unanswerable: bool = False,
        force_rebuild: bool = False,
    ) -> PartitionIndex:
        cache_g = grade if grade is not None else 0
        key = (major, cache_g, include_unanswerable)
        if not force_rebuild and key in self._partitions:
            return self._partitions[key]

        subset_meta: list[ChunkMeta] = []
        id_to_pos: dict[int, int] = {}
        dense_pos: list[int] = []
        dense_vecs: list[np.ndarray] = []

        for meta, vec in zip(self._chunks, self._vectors):
            if meta.major != major:
                continue
            if grade is not None and meta.grade != grade:
                continue
            pos = len(subset_meta)
            subset_meta.append(meta)
            id_to_pos[meta.chunk_id] = pos
            if vec is not None:
                dense_pos.append(pos)
                dense_vecs.append(vec)

        # 仅当全部向量维度一致时才堆叠成二维 float32 矩阵，避免混入不同 Embedding 模型产出的向量
        matrix: np.ndarray | None = None
        if dense_vecs:
            dim = dense_vecs[0].shape[0]
            compatible = [v for v in dense_vecs if v.shape[0] == dim]
            if len(compatible) == len(dense_vecs):
                matrix = np.vstack(dense_vecs).astype(np.float32, copy=False)

        self._delegate._load_custom_terms(db, major, grade)
        tokenized = [
            tokenize_for_bm25(m.text) or ["_empty_"] for m in subset_meta
        ]
        bm25 = BM25Okapi(tokenized) if subset_meta else None

        part = PartitionIndex(
            major=major,
            grade=cache_g,
            include_unanswerable=include_unanswerable,
            fingerprint=f"fixed512:{self._corpus_hash}:{major}:{cache_g}",
            chunks=subset_meta,
            id_to_pos=id_to_pos,
            dense_pos=dense_pos,
            matrix=matrix,
            bm25=bm25,
            tokenized_corpus=tokenized,
        )
        self._partitions[key] = part
        return part

    def search_dense(
        self, part: PartitionIndex, query_vec: np.ndarray, top_k: int = 20
    ) -> list[tuple[ChunkMeta, float]]:
        """在 L2 归一化矩阵上以点积计算余弦相似度，并用 `argpartition` 抽取局部 Top-K。"""
        return self._delegate.search_dense(part, query_vec, top_k=top_k)

    def search_sparse(
        self, db: Session, part: PartitionIndex, query: str, top_k: int = 20
    ) -> list[tuple[ChunkMeta, float]]:
        return self._delegate.search_sparse(db, part, query, top_k=top_k)
