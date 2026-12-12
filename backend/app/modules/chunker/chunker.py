"""切片器：Block → Chunk（行级结构化模板 + 正文段落切片）。

MVP 范围：
- 表格块 → 每行一个 chunk（table_row，含 is_subtotal、course_code、credit 等结构化字段）；
- 正文/标题块 → prose chunk（按句子切分，父块 = 段落，子块 = 句子）。
- 关键正确性点：`_row_to_text` 字段名与值不得错位。
"""
from __future__ import annotations

import json
import re
from typing import Any


def chunk_blocks(document_id: int, doc_code: str, grade: int, blocks: list) -> list[dict]:
    chunks: list[dict] = []
    for bi, blk in enumerate(blocks):
        if blk.block_type == "table" and blk.table:
            chunks.extend(_chunk_table(document_id, doc_code, grade, blk, bi))
        else:
            chunks.extend(_chunk_text(document_id, doc_code, grade, blk, bi))
    # 分配 seq
    for i, c in enumerate(chunks):
        c["seq_in_block"] = c.get("seq_in_block", 0)
    return chunks


def _chunk_table(document_id, doc_code, grade, blk, block_idx) -> list[dict]:
    pt = blk.table
    out: list[dict] = []
    headers = pt.headers
    credit_col = pt.credit_col
    # 表头 chunk
    out.append({
        "chunk_type": "table_header",
        "text": " | ".join(headers),
        "structured_json": json.dumps({"headers": headers, "credit_col": credit_col}, ensure_ascii=False),
        "grade": grade, "doc_code": doc_code,
        "page_no": blk.page_start, "table_no": pt.table_no, "row_no": None,
        "course_code": None, "is_subtotal": 0, "has_inherited": 0,
    })
    for ri, row in enumerate(pt.rows):
        text, fields = _row_to_text(headers, row.cells, credit_col)
        course_code = fields.get("course_code")
        out.append({
            "chunk_type": "table_row",
            "text": text,
            "structured_json": json.dumps(fields, ensure_ascii=False),
            "grade": grade, "doc_code": doc_code,
            "page_no": row.page_no, "table_no": pt.table_no, "row_no": ri + 1,
            "course_code": course_code,
            "is_subtotal": 1 if row.is_subtotal else 0,
            "has_inherited": 0,
        })
    return out


def _row_to_text(headers: list[str], cells: list[str], credit_col: int | None) -> tuple[str, dict]:
    """字段名与值对齐，输出「字段：值；字段：值」与结构化字段。"""
    fields: dict[str, Any] = {}
    parts: list[str] = []
    n = max(len(headers), len(cells))
    for i in range(n):
        h = (headers[i] if i < len(headers) else "").strip()
        v = (cells[i] if i < len(cells) else "").strip()
        if not h and not v:
            continue
        if not h:
            h = f"列{i + 1}"
        fields[h] = v
        parts.append(f"{h}：{v}")
    # 抽取常用字段
    course_name = _pick(fields, ["课程名称", "课程", "名称"])
    course_code = _pick(fields, ["课程编号", "课程号", "编号"])
    credit = _pick(fields, ["学分", "学分数"])
    module = _pick(fields, ["课程模块", "模块", "课程类别", "类别"])
    semester = _pick(fields, ["开课学期", "学期", "开课时间"])
    hours = _pick(fields, ["学时", "总学时"])
    fields.setdefault("course_name", course_name or "")
    fields.setdefault("course_code", course_code or "")
    fields.setdefault("credit", _to_float(credit))
    fields.setdefault("module", module or "")
    fields.setdefault("semester", semester or "")
    fields.setdefault("hours", _to_float(hours))
    return "；".join(parts), fields


def _pick(fields: dict, keys: list[str]) -> str:
    for k in keys:
        if k in fields and fields[k]:
            return fields[k]
    return ""


def _to_float(s: str) -> float | None:
    if not s:
        return None
    m = re.search(r"\d+(?:\.\d+)?", s)
    return float(m.group()) if m else None


def _chunk_text(document_id, doc_code, grade, blk, block_idx) -> list[dict]:
    out: list[dict] = []
    text = blk.text_plain or blk.heading
    if not text.strip():
        return out
    # 父块
    out.append({
        "chunk_type": "prose",
        "text": text,
        "structured_json": json.dumps({"heading": blk.heading, "depth": blk.depth, "path": blk.path}, ensure_ascii=False),
        "grade": grade, "doc_code": doc_code,
        "page_no": blk.page_start, "table_no": None, "row_no": None,
        "course_code": None, "is_subtotal": 0, "has_inherited": 0,
    })
    # 子块：按句子切（MVP：长句再按标点拆）
    for sent in _split_sentences(text):
        if sent.strip():
            out.append({
                "chunk_type": "clause",
                "text": sent,
                "structured_json": json.dumps({"parent": text[:80], "path": blk.path}, ensure_ascii=False),
                "grade": grade, "doc_code": doc_code,
                "page_no": blk.page_start, "table_no": None, "row_no": None,
                "course_code": None, "is_subtotal": 0, "has_inherited": 0,
            })
    return out


def _split_sentences(text: str) -> list[str]:
    parts = re.split(r"(?<=[。；！？!?])", text)
    return [p for p in parts if p.strip()]
