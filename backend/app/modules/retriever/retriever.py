"""检索器：BM25 稀疏检索 + RRF 融合 + 版本过滤。

MVP 说明：
- 向量检索留接口（需嵌入 API），未配置时降级纯 BM25（方案 §7.3 降级链）。
- 版本隔离：hard filter 按 grade。
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field

import jieba
from rank_bm25 import BM25Okapi

from app.db.models import Chunk


@dataclass
class Hit:
    chunk_id: int
    score: float
    text: str
    grade: int
    doc_code: str
    chunk_type: str
    page_no: int
    table_no: str | None
    row_no: int | None
    course_code: str | None
    is_subtotal: bool
    structured_json: str | None


def tokenize(text: str) -> list[str]:
    text = re.sub(r"[^\u4e00-\u9fffA-Za-z0-9]", " ", text)
    toks = [t for t in jieba.lcut(text) if t.strip()]
    return toks


# chunk_type 权重：结构化课程表行 > 表头 > 正文 > 句子/普通表
CHUNK_TYPE_WEIGHT = {
    "table_row": 2.5,
    "table_header": 1.5,
    "prose": 1.0,
    "clause": 0.7,
    "table_note": 0.7,
}


class HybridRetriever:
    def __init__(self, db_session, grade: int | None = None) -> None:
        self.s = db_session
        self.grade = grade
        self._index: list[Chunk] = []
        self._bm25: BM25Okapi | None = None
        self._build()

    def _build(self) -> None:
        q = self.s.query(Chunk)
        if self.grade:
            q = q.filter(Chunk.grade == self.grade)
        self._index = q.all()
        if self._index:
            corpus = [tokenize(c.text) for c in self._index]
            self._bm25 = BM25Okapi(corpus)

    def search(self, query: str, top_k: int = 20) -> list[Hit]:
        if not self._index or self._bm25 is None:
            return []
        toks = tokenize(query)
        scores = self._bm25.get_scores(toks)
        # 按 chunk_type 加权：结构化课程行优先
        weighted = []
        for i, c in enumerate(self._index):
            w = CHUNK_TYPE_WEIGHT.get(c.chunk_type, 1.0)
            weighted.append(scores[i] * w)
        ranked = sorted(range(len(weighted)), key=lambda i: weighted[i], reverse=True)[:top_k]
        hits: list[Hit] = []
        for i in ranked:
            c = self._index[i]
            hits.append(Hit(
                chunk_id=c.id, score=float(weighted[i]), text=c.text, grade=c.grade,
                doc_code=c.doc_code, chunk_type=c.chunk_type, page_no=c.page_no,
                table_no=c.table_no, row_no=c.row_no, course_code=c.course_code,
                is_subtotal=bool(c.is_subtotal), structured_json=c.structured_json,
            ))
        return hits


def rrf_fuse(ranked_lists: list[list[Hit]], k: int = 60, top_k: int = 20) -> list[Hit]:
    """Reciprocal Rank Fusion。"""
    scores: dict[int, float] = {}
    meta: dict[int, Hit] = {}
    for lst in ranked_lists:
        for rank, hit in enumerate(lst):
            scores[hit.chunk_id] = scores.get(hit.chunk_id, 0.0) + 1.0 / (k + rank + 1)
            meta[hit.chunk_id] = hit
    fused = sorted(scores.items(), key=lambda kv: kv[1], reverse=True)[:top_k]
    out = []
    for cid, sc in fused:
        h = meta[cid]
        h.score = sc
        out.append(h)
    return out


def max_score_norm(hits: list[Hit]) -> list[Hit]:
    if not hits:
        return hits
    mx = max(h.score for h in hits) or 1.0
    for h in hits:
        h.score = h.score / mx
    return hits
