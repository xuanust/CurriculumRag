"""父子结构化切片器（实现 v1.2 §3.4 与 §4.3 的表格行级模板切片）。

职责：
    将解析器产出的逻辑父块 `BlockDraft` 切分为适合混合检索的子块 `ChunkDraft`：
    表格按“表头 + 逐行键值对 + 表注”拆解并注入路径/模块/小计语境标签；正文按句末标点与条款边界切分；
    同时保留固定长度基线切片（`fixed_length`）供消融评测使用。

输入 / 输出：
    - 输入：`BlockDraft` 列表、`major`/`grade`/`doc_code` 及切片策略名。
    - 输出：带溯源信息（页码/表号/行号/课程码/小计标记）与 SHA-256 哈希的 `ChunkDraft` 列表。

上下游调用关系：
    - 上游依赖：`app.core.config.get_settings`、`app.modules.parser.parser.BlockDraft`。
    - 下游调用方：`app.modules.admin.service`、`app.modules.retriever.index`；`estimate_tokens` 被 `app.modules.generator.context_builder` 复用。
"""
from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass
from typing import Any

from app.core.config import get_settings
from app.modules.parser.parser import BlockDraft

_SENTENCE_SPLIT_RE = re.compile(r"(?<=[。！？；\n])")
_CLAUSE_PREFIX_RE = re.compile(r"^\s*(?:\d+(?:\.\d+)*[\.、\s]|[（(][一二三四五六七八九十\d]+[）)])")
_COURSE_CODE_RE = re.compile(r"^[A-Za-z0-9]{4,16}$")


@dataclass
class ChunkDraft:
    """子检索块草稿，携带所属父块索引、溯源字段与内容哈希。"""

    block_order_index: int
    chunk_type: str  # clause | table_row | table_note | table_header | prose
    seq_in_block: int
    text: str
    structured_json: dict[str, Any] | None
    major: str
    grade: int
    doc_code: str
    page_no: int
    row_no: int | None
    table_no: str | None
    course_code: str | None
    module_code: str | None
    token_len: int
    has_inherited: int
    is_subtotal: int
    chunk_hash: str


def estimate_tokens(text: str) -> int:
    """中英文混合轻量 token 估算器（规避引入重型分词器的内存与启动开销）。"""
    if not text:
        return 0
    cjk = sum(1 for c in text if "\u4e00" <= c <= "\u9fff")
    ascii_words = len(re.findall(r"[A-Za-z0-9_.+-]+", text))
    other = max(0, len(text) - cjk) // 4
    return max(1, cjk + ascii_words + other)


def compute_chunk_hash(
    text: str, doc_code: str, page_no: int, row_no: int | None
) -> str:
    """基于文本与来源定位（文档码/页码/行号）计算 SHA-256，用于去重与增量变更识别。"""
    raw = f"{text}|{doc_code}|{page_no}|{row_no if row_no is not None else ''}"
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


class Chunker:
    """将逻辑父块切分为面向混合检索的子块集合。"""

    def __init__(
        self,
        chunk_max_tokens: int | None = None,
        chunk_min_tokens: int | None = None,
    ) -> None:
        settings = get_settings()
        self.max_tokens = chunk_max_tokens or settings.chunk_max_tokens
        self.min_tokens = chunk_min_tokens or settings.chunk_min_tokens

    def chunk_document(
        self,
        blocks: list[BlockDraft],
        *,
        major: str,
        grade: int,
        doc_code: str,
        strategy: str = "row_structured",
    ) -> list[ChunkDraft]:
        chunks: list[ChunkDraft] = []
        for blk in blocks:
            chunks.extend(
                self.chunk_block(
                    blk,
                    major=major,
                    grade=grade,
                    doc_code=doc_code,
                    strategy=strategy,
                )
            )
        return chunks

    def chunk_block(
        self,
        blk: BlockDraft,
        *,
        major: str,
        grade: int,
        doc_code: str,
        strategy: str = "row_structured",
    ) -> list[ChunkDraft]:
        if strategy == "fixed_length":
            return self._chunk_fixed(blk, major=major, grade=grade, doc_code=doc_code)
        if blk.block_type == "table" and blk.structured_json:
            return self._chunk_table(blk, major=major, grade=grade, doc_code=doc_code)
        return self._chunk_prose(blk, major=major, grade=grade, doc_code=doc_code)

    def _chunk_table(
        self,
        blk: BlockDraft,
        *,
        major: str,
        grade: int,
        doc_code: str,
    ) -> list[ChunkDraft]:
        out: list[ChunkDraft] = []
        tbl = (blk.structured_json or {}).get("table") or {}
        headers = [h["name"] for h in tbl.get("header", [])]
        table_no = tbl.get("table_no") or blk.block_no
        rows = tbl.get("rows", [])
        footnotes = tbl.get("footnotes", [])
        heading = blk.heading or f"表{table_no or ''}"
        # 超过 14 列通常为毕业要求支撑矩阵等宽表，需过滤空值与自动列号以防稀释语义
        is_wide_matrix = len(headers) > 14
        seq = 0

        # 1. 表头块（table_header）：保留表名与字段清单，便于回答“该表包含哪些信息”
        if headers:
            disp_headers = [
                "课程类别"
                if (h == "列" and not is_wide_matrix)
                else h
                for h in headers
                if not (is_wide_matrix and re.fullmatch(r"列(?:_\d+)?", h))
            ]
            hdr_text = f"【{heading}｜表头｜{blk.path}】\n字段：{'、'.join(disp_headers)}"
            out.append(
                ChunkDraft(
                    block_order_index=blk.order_index,
                    chunk_type="table_header",
                    seq_in_block=seq,
                    text=hdr_text,
                    structured_json={"header": headers, "table_no": table_no},
                    major=major,
                    grade=grade,
                    doc_code=doc_code,
                    page_no=blk.page_start,
                    row_no=None,
                    table_no=table_no,
                    course_code=None,
                    module_code=blk.module_code,
                    token_len=estimate_tokens(hdr_text),
                    has_inherited=0,
                    is_subtotal=0,
                    chunk_hash=compute_chunk_hash(hdr_text, doc_code, blk.page_start, None),
                )
            )
            seq += 1

        # 2. 数据行块（table_row）：一行一个独立切片，渲染为“字段：值”叙述体并附带语境前缀，
        #    小计行显式标注“非要求学分”，防止下游模型误把分组小计当作模块学分要求。
        for row in rows:
            row_no = row.get("row_no")
            page_no = int(row.get("page") or blk.page_start)
            cells: dict[str, Any] = row.get("cells") or {}
            inherited = row.get("inherited_fields") or []
            is_sub = 1 if row.get("is_subtotal") else 0
            mod_code = row.get("module_code") or blk.module_code

            raw_code = str(cells.get("课程编码") or "").strip()
            course_code = raw_code if _COURSE_CODE_RE.match(raw_code) else None

            pairs: list[str] = []
            for h in headers:
                if h == "序号":
                    continue
                if is_wide_matrix and re.fullmatch(r"列(?:_\d+)?", h):
                    continue
                val = str(cells.get(h, "") or "").strip()
                if is_wide_matrix and not val:
                    continue
                if not val:
                    val = "（未标注）"
                label = "课程类别" if (h == "列" and not is_wide_matrix) else h
                pairs.append(f"{label}：{val}")

            if not pairs:
                continue

            sub_tag = "｜小计行（非要求学分）" if is_sub else ""
            mod_tag = f"｜{mod_code}" if mod_code else ""
            body = "；".join(pairs) + "。"
            row_text = f"【{heading}｜第{row_no}行｜{blk.path}{mod_tag}{sub_tag}】\n{body}"

            # 安全截断：防止超宽矩阵单行撑爆 Embedding 输入窗口
            if estimate_tokens(row_text) > self.max_tokens * 2:
                row_text = row_text[: self.max_tokens * 3]

            row_meta = dict(cells)
            row_meta["_inherited_fields"] = inherited
            row_meta["_is_subtotal"] = bool(is_sub)
            row_meta["_module_code"] = mod_code

            out.append(
                ChunkDraft(
                    block_order_index=blk.order_index,
                    chunk_type="table_row",
                    seq_in_block=seq,
                    text=row_text,
                    structured_json=row_meta,
                    major=major,
                    grade=grade,
                    doc_code=doc_code,
                    page_no=page_no,
                    row_no=row_no,
                    table_no=table_no,
                    course_code=course_code,
                    module_code=mod_code,
                    token_len=estimate_tokens(row_text),
                    has_inherited=1 if inherited else 0,
                    is_subtotal=is_sub,
                    chunk_hash=compute_chunk_hash(row_text, doc_code, page_no, row_no),
                )
            )
            seq += 1

        # 3. 表注块（table_note）：独立成块以免被数据行截断，保留选课限制与例外说明
        for fn in footnotes:
            fn_clean = fn.strip()
            if not fn_clean:
                continue
            note_text = f"【{heading}｜表注｜{blk.path}】\n{fn_clean}"
            out.append(
                ChunkDraft(
                    block_order_index=blk.order_index,
                    chunk_type="table_note",
                    seq_in_block=seq,
                    text=note_text,
                    structured_json={"footnote": fn_clean, "table_no": table_no},
                    major=major,
                    grade=grade,
                    doc_code=doc_code,
                    page_no=blk.page_end,
                    row_no=None,
                    table_no=table_no,
                    course_code=None,
                    module_code=blk.module_code,
                    token_len=estimate_tokens(note_text),
                    has_inherited=0,
                    is_subtotal=0,
                    chunk_hash=compute_chunk_hash(note_text, doc_code, blk.page_end, None),
                )
            )
            seq += 1

        return out

    def _chunk_prose(
        self,
        blk: BlockDraft,
        *,
        major: str,
        grade: int,
        doc_code: str,
    ) -> list[ChunkDraft]:
        raw = blk.text_plain.strip()
        if not raw:
            return []

        parts = [p.strip() for p in _SENTENCE_SPLIT_RE.split(raw) if p.strip()]
        if not parts:
            parts = [raw]

        prefix = f"【{blk.path}｜第{blk.page_start}页】\n"
        prefix_tok = estimate_tokens(prefix)
        budget = max(80, self.max_tokens - prefix_tok)

        groups: list[str] = []
        buf: list[str] = []
        buf_tok = 0

        for part in parts:
            ptok = estimate_tokens(part)
            # 若缓冲区过短且紧接编号条款前缀，暂不切开以免孤立生成碎片标题块
            if buf and (buf_tok + ptok > budget) and not (
                _CLAUSE_PREFIX_RE.match(part) and buf_tok < self.min_tokens
            ):
                groups.append("".join(buf).strip())
                buf = [part]
                buf_tok = ptok
            else:
                buf.append(part)
                buf_tok += ptok
        if buf:
            tail = "".join(buf).strip()
            # 尾部余块小于最小阈值时回并进前一块，避免检索召回无上下文短碎片
            if groups and estimate_tokens(tail) < self.min_tokens:
                groups[-1] = groups[-1] + "\n" + tail
            else:
                groups.append(tail)

        # 若存在无标点超长段导致仍超出上限，则按字符窗口硬切兜底
        final_groups: list[str] = []
        max_chars = max(200, budget * 2)
        for g in groups:
            if estimate_tokens(g) <= budget * 1.4:
                final_groups.append(g)
            else:
                for i in range(0, len(g), max_chars):
                    final_groups.append(g[i : i + max_chars])

        ctype = "clause" if blk.block_type == "clause_group" else "prose"
        out: list[ChunkDraft] = []
        for seq, g in enumerate(final_groups):
            text = prefix + g
            out.append(
                ChunkDraft(
                    block_order_index=blk.order_index,
                    chunk_type=ctype,
                    seq_in_block=seq,
                    text=text,
                    structured_json=None,
                    major=major,
                    grade=grade,
                    doc_code=doc_code,
                    page_no=blk.page_start,
                    row_no=None,
                    table_no=None,
                    course_code=None,
                    module_code=blk.module_code,
                    token_len=estimate_tokens(text),
                    has_inherited=0,
                    is_subtotal=0,
                    chunk_hash=compute_chunk_hash(text, doc_code, blk.page_start, seq),
                )
            )
        return out

    def _chunk_fixed(
        self,
        blk: BlockDraft,
        *,
        major: str,
        grade: int,
        doc_code: str,
    ) -> list[ChunkDraft]:
        """固定长度基线切片（约 512 token / 750 字符窗口），仅用于 A2/B2/C2 消融评测对比。"""
        raw = blk.text_plain.strip()
        if not raw:
            return []
        max_chars = 750
        out: list[ChunkDraft] = []
        for seq, i in enumerate(range(0, len(raw), max_chars)):
            piece = raw[i : i + max_chars]
            out.append(
                ChunkDraft(
                    block_order_index=blk.order_index,
                    chunk_type="prose",
                    seq_in_block=seq,
                    text=piece,
                    structured_json=None,
                    major=major,
                    grade=grade,
                    doc_code=doc_code,
                    page_no=blk.page_start,
                    row_no=None,
                    table_no=blk.block_no,
                    course_code=None,
                    module_code=blk.module_code,
                    token_len=estimate_tokens(piece),
                    has_inherited=0,
                    is_subtotal=0,
                    chunk_hash=compute_chunk_hash(piece, doc_code, blk.page_start, seq),
                )
            )
        return out
