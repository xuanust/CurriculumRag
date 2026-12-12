"""切片器：Block → Chunk（课程表行级结构化 + 正文句子切片）。

- 课程表 → 每行一个 table_row chunk，含课程名/编码/学分/学时/学期/模块等结构化字段；
- 正文/标题 → prose/clause chunk（父块段落 + 子块句子）。
- 关键正确性点：`_row_to_text` 字段名与值不得错位（§8.1）。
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
    return chunks


def _chunk_table(document_id, doc_code, grade, blk, block_idx) -> list[dict]:
    pt = blk.table
    out: list[dict] = []
    headers = pt.headers
    module = getattr(blk, "module", "") or ""
    col_idx = _locate_columns(headers)

    if not pt.is_course_table:
        # 普通表格：整表作为一个 prose 类 chunk（简化）
        out.append({
            "chunk_type": "table_note",
            "text": " | ".join(headers) + "\n" + "\n".join(" | ".join(r.cells) for r in pt.rows),
            "structured_json": json.dumps({"headers": headers, "module": module}, ensure_ascii=False),
            "grade": grade, "doc_code": doc_code,
            "page_no": blk.page_start, "table_no": pt.table_no, "row_no": None,
            "course_code": None, "module_code": module, "is_subtotal": 0, "has_inherited": 0,
        })
        return out

    # 课程表：表头 chunk
    out.append({
        "chunk_type": "table_header",
        "text": " | ".join(headers),
        "structured_json": json.dumps({"headers": headers, "module": module}, ensure_ascii=False),
        "grade": grade, "doc_code": doc_code,
        "page_no": blk.page_start, "table_no": pt.table_no, "row_no": None,
        "course_code": None, "module_code": module, "is_subtotal": 0, "has_inherited": 0,
    })

    for ri, row in enumerate(pt.rows):
        fields = _extract_course_fields(headers, row.cells, col_idx)
        text = _row_to_text(headers, row.cells)
        out.append({
            "chunk_type": "table_row",
            "text": text,
            "structured_json": json.dumps(fields, ensure_ascii=False),
            "grade": grade, "doc_code": doc_code,
            "page_no": row.page_no, "table_no": pt.table_no, "row_no": ri + 1,
            "course_code": fields.get("course_code") or None,
            "module_code": fields.get("module") or module,
            "is_subtotal": 1 if row.is_subtotal else 0,
            "has_inherited": 0,
        })
    return out


def _locate_columns(headers: list[str]) -> dict[str, int]:
    from app.modules.parser.parser import COL_HINTS

    idx: dict[str, int] = {}
    for i, h in enumerate(headers):
        for key, hints in COL_HINTS.items():
            if key not in idx and any(k in h for k in hints):
                idx[key] = i
                break
    return idx


def _extract_course_fields(headers: list[str], cells: list[str], col_idx: dict) -> dict:
    def get(key):
        i = col_idx.get(key)
        return cells[i].strip() if (i is not None and i < len(cells)) else ""

    course_name = get("course_name")
    course_code = get("course_code")
    credit = get("credit")
    hours = get("hours") or get("theo_hours")
    semester = get("semester")

    fields: dict[str, Any] = {
        "course_name": course_name,
        "course_code": course_code,
        "credit": _to_float(credit),
        "hours": _to_float(hours),
        "semester": semester,
    }
    # 模块从 block 传入时在 _chunk_table 补充；此处占位
    return fields


def _row_to_text(headers: list[str], cells: list[str]) -> str:
    """字段名与值对齐，输出「字段：值；字段：值」。"""
    parts = []
    for i in range(min(len(headers), len(cells))):
        h = headers[i].strip()
        v = cells[i].strip()
        if not h or not v:
            continue
        parts.append(f"{h}：{v}")
    return "；".join(parts)


def _to_float(s: str) -> float | None:
    if not s:
        return None
    m = re.search(r"-?\d+(?:\.\d+)?", s)
    return float(m.group()) if m else None


def _chunk_text(document_id, doc_code, grade, blk, block_idx) -> list[dict]:
    out: list[dict] = []
    text = blk.text_plain or blk.heading
    if not text.strip():
        return out
    module = getattr(blk, "module", "") or ""
    out.append({
        "chunk_type": "prose",
        "text": text,
        "structured_json": json.dumps({"heading": blk.heading, "depth": blk.depth, "module": module}, ensure_ascii=False),
        "grade": grade, "doc_code": doc_code,
        "page_no": blk.page_start, "table_no": None, "row_no": None,
        "course_code": None, "module_code": module, "is_subtotal": 0, "has_inherited": 0,
    })
    for sent in _split_sentences(text):
        if sent.strip():
            out.append({
                "chunk_type": "clause",
                "text": sent,
                "structured_json": json.dumps({"parent": text[:80], "module": module}, ensure_ascii=False),
                "grade": grade, "doc_code": doc_code,
                "page_no": blk.page_start, "table_no": None, "row_no": None,
                "course_code": None, "module_code": module, "is_subtotal": 0, "has_inherited": 0,
            })
    return out


def _split_sentences(text: str) -> list[str]:
    parts = re.split(r"(?<=[。；！？!?])", text)
    return [p for p in parts if p.strip()]
