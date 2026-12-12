"""解析器：PDF/DOCX → blocks（正文层级 + 表格结构化 + 小计行识别）。

MVP 范围：
- 支持 .pdf（pdfplumber 逐页文本 + 表格）与 .docx（段落 + 表格）。
- 输出 Block：section（标题）/ table（表格，structured_json 存行）/ prose（正文段落）。
- 关键正确性点：小计行识别（subtotal_keywords），漏标即 P0。
"""
from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

SUBTOTAL_KEYWORDS = ["小计", "合计", "总计", "合 计", "小 计", "总 计"]
HEADING_PATTERNS = [
    (1, re.compile(r"^第[一二三四五六七八九十]+[章节篇部分]\s*")),
    (2, re.compile(r"^[一二三四五六七八九十]+、")),
    (3, re.compile(r"^（[一二三四五六七八九十]+）")),
    (3, re.compile(r"^\d+(\.\d+)*\s*[、．.]?\s*[\u4e00-\u9fff]")),
]
CREDIT_ALIASES = ["学分", "学分数"]
CREDIT_HINT = "学分"


@dataclass
class ParsedRow:
    cells: list[str]
    page_no: int
    is_subtotal: bool = False


@dataclass
class ParsedTable:
    table_no: str
    caption: str = ""
    headers: list[str] = field(default_factory=list)
    rows: list[ParsedRow] = field(default_factory=list)
    credit_col: int | None = None


@dataclass
class ParsedBlock:
    block_type: str  # section/table/prose
    heading: str = ""
    path: str = ""
    depth: int = 1
    page_start: int = 1
    page_end: int = 1
    text_plain: str = ""
    table: ParsedTable | None = None


def sha256_file(path: str) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def parse_document(path: str) -> tuple[list[ParsedBlock], int]:
    """返回 (blocks, page_count)。"""
    ext = Path(path).suffix.lower()
    if ext == ".pdf":
        return _parse_pdf(path)
    if ext in (".docx", ".doc"):
        return _parse_docx(path)
    raise ValueError(f"不支持的文件类型: {ext}")


# ---------- PDF ----------

def _parse_pdf(path: str) -> tuple[list[ParsedBlock], int]:
    import pdfplumber

    blocks: list[ParsedBlock] = []
    with pdfplumber.open(path) as pdf:
        for page_no, page in enumerate(pdf.pages, start=1):
            # 表格优先
            tables = page.extract_tables()
            for ti, tbl in enumerate(tables, start=1):
                pt = _build_table(tbl, page_no, f"{page_no}-{ti}")
                blocks.append(_table_block(pt))
            # 正文文本
            text = page.extract_text() or ""
            for line in text.splitlines():
                line = line.strip()
                if not line:
                    continue
                if _is_heading(line):
                    blocks.append(ParsedBlock("section", heading=line, page_start=page_no, page_end=page_no, depth=_heading_depth(line)))
                else:
                    blocks.append(ParsedBlock("prose", text_plain=line, page_start=page_no, page_end=page_no))
        page_count = len(pdf.pages)
    return blocks, page_count


# ---------- DOCX ----------

def _parse_docx(path: str) -> tuple[list[ParsedBlock], int]:
    import docx

    doc = docx.Document(path)
    blocks: list[ParsedBlock] = []
    page_no = 1  # docx 无分页信息，统一 page 1
    for para in doc.paragraphs:
        t = para.text.strip()
        if not t:
            continue
        if _is_heading(t):
            blocks.append(ParsedBlock("section", heading=t, page_start=1, page_end=1, depth=_heading_depth(t)))
        else:
            blocks.append(ParsedBlock("prose", text_plain=t, page_start=1, page_end=1))
    for ti, tbl in enumerate(doc.tables, start=1):
        rows = []
        for r in tbl.rows:
            cells = [c.text.strip() for c in r.cells]
            rows.append(cells)
        pt = _build_table(rows, 1, f"t{ti}")
        blocks.append(_table_block(pt))
    return blocks, 1


# ---------- 表格处理 ----------

def _build_table(raw_rows: list[list[str]], page_no: int, table_no: str) -> ParsedTable:
    # 去空行
    rows = [r for r in raw_rows if any((c or "").strip() for c in r)]
    if not rows:
        return ParsedTable(table_no=table_no)
    header_rows = 2 if len(rows) >= 3 else 1
    headers = rows[0]
    credit_col = None
    for i, h in enumerate(headers):
        if CREDIT_HINT in (h or "") or any(a in (h or "") for a in CREDIT_ALIASES):
            credit_col = i
            break
    parsed_rows: list[ParsedRow] = []
    for r in rows[header_rows:]:
        is_sub = _detect_subtotal(r)
        parsed_rows.append(ParsedRow(cells=r, page_no=page_no, is_subtotal=is_sub))
    return ParsedTable(table_no=table_no, headers=headers, rows=parsed_rows, credit_col=credit_col)


def _detect_subtotal(row: list[str]) -> bool:
    """小计行识别：任一单元格命中关键词，或首列命中。"""
    for c in row:
        s = (c or "").strip()
        for kw in SUBTOTAL_KEYWORDS:
            if kw in s:
                return True
    return False


def _table_block(pt: ParsedTable) -> ParsedBlock:
    text = " | ".join(pt.headers) + "\n" + "\n".join(" | ".join(r.cells) for r in pt.rows)
    return ParsedBlock(
        block_type="table",
        heading=pt.caption,
        text_plain=text,
        table=pt,
        page_start=pt.rows[0].page_no if pt.rows else 1,
        page_end=pt.rows[-1].page_no if pt.rows else 1,
    )


# ---------- 标题识别 ----------

def _is_heading(line: str) -> bool:
    if len(line) > 40:
        return False
    for depth, pat in HEADING_PATTERNS:
        if pat.match(line):
            return True
    # 短行 + 无句末标点 → 疑似标题
    if len(line) <= 18 and not re.search(r"[。；，、：]$", line):
        if re.search(r"(体系|方案|要求|结构|安排|说明|原则|课程|模块)", line):
            return True
    return False


def _heading_depth(line: str) -> int:
    for depth, pat in HEADING_PATTERNS:
        if pat.match(line):
            return depth
    return 1
