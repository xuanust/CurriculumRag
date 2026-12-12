"""解析器：PDF/DOCX → blocks（正文层级 + 表格结构化 + 小计行识别 + 模块追踪）。

MVP 关键能力：
- 2020 版乱码 PDF 的数字修复（legacy_repair）；
- 课程表字段识别（课程名称/编码/学分/学时/学期/模块）；
- 小计行识别（漏标即 P0）；
- 模块追踪（"5.1 公共基础模块课程"等标题 → 表格行归属）。
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from app.modules.parser.legacy_repair import repair_digits, repair_text

SUBTOTAL_KEYWORDS = ["小计", "合计", "总计", "合 计", "小 计", "总 计", "共计"]

# 课程表表头关键词（用于列定位；按优先级，先精确后包含）
COL_HINTS = {
    "course_name": ["课程名称", "课程名"],
    "course_code": ["课程编码", "课程编号", "课程号"],
    "credit": ["学分"],
    "theo_hours": ["理论学时"],
    "prac_hours": ["实践", "实验", "课外"],
    "hours": ["总学时"],
    "semester": ["修读学期", "开课学期"],
    "remark": ["备注"],
}

# 模块标题：必须 "5.x" 或 "5.x.y" 编号开头（避免误匹配表格行与"5 章节名"）
MODULE_TITLE_RE = re.compile(r"^5\.\d+(?:\.\d+)*\s*([\u4e00-\u9fff（(].*)$")
# 方向课标题（无编号，如"国产软件开发方向"）
DIRECTION_RE = re.compile(r"^(.{2,20}?(?:方向|课组|选修课组))\s*$")

# 2020 版（legacy）模块标题关键词：纯汉字，数字乱码
LEGACY_MODULE_KEYS = [
    "公共基础课程", "通识教育课程", "专业类平台课", "专业核心课",
    "个性选修课", "创新创业教育课程", "公共基础课",
]

HEADING_PATTERNS = [
    (1, re.compile(r"^第[一二三四五六七八九十]+[章节篇部分]\s*")),
    (2, re.compile(r"^[一二三四五六七八九十]+、")),
    (3, re.compile(r"^\d+(\.\d+)*\s*[\u4e00-\u9fff]")),
]


@dataclass
class ParsedRow:
    cells: list[str]
    page_no: int
    is_subtotal: bool = False


@dataclass
class ParsedTable:
    table_no: str
    headers: list[str] = field(default_factory=list)
    rows: list[ParsedRow] = field(default_factory=list)
    credit_col: int | None = None
    is_course_table: bool = False


@dataclass
class ParsedBlock:
    block_type: str  # section/table/prose
    heading: str = ""
    path: str = ""
    depth: int = 1
    module: str = ""
    page_start: int = 1
    page_end: int = 1
    text_plain: str = ""
    table: ParsedTable | None = None


def _clean(text: str) -> str:
    """清理 PDF 提取文本中的控制字符（退格 \x08 等）。"""
    import re as _re

    return _re.sub(r"[\x00-\x08\x0b\x0c\x0e-\x1f]", "", text or "")


def _clean_module(name: str) -> str:
    """清理模块名：去冒号、去括号内容（如"专业核心课（必修）"→"专业核心课"）。"""
    import re as _re

    name = _re.sub(r"[（(][^）)]*[）)]?", "", name or "")
    return name.strip("：: ").strip()


def parse_document(path: str, legacy: bool = False) -> tuple[list[ParsedBlock], int]:
    ext = Path(path).suffix.lower()
    if ext == ".pdf":
        return _parse_pdf(path, legacy)
    if ext in (".docx", ".doc"):
        return _parse_docx(path, legacy)
    raise ValueError(f"不支持的文件类型: {ext}")


# ---------- PDF ----------

def _parse_pdf(path: str, legacy: bool) -> tuple[list[ParsedBlock], int]:
    import pdfplumber

    blocks: list[ParsedBlock] = []
    current_module = ""
    path_stack: list[tuple[int, str]] = []

    with pdfplumber.open(path) as pdf:
        for page_no, page in enumerate(pdf.pages, start=1):
            # 先处理文本（识别模块标题，更新 current_module），再处理表格（归属正确模块）
            text = page.extract_text() or ""
            for line in text.splitlines():
                line = _clean(repair_text(line) if legacy else line).strip()
                if not line:
                    continue
                # 模块标题追踪
                m = MODULE_TITLE_RE.match(line)
                if m:
                    current_module = _clean_module(m.group(1))
                    while path_stack and path_stack[-1][0] >= 2:
                        path_stack.pop()
                    path_stack.append((2, current_module))
                    blocks.append(ParsedBlock("section", heading=line, depth=2,
                                              module=current_module, page_start=page_no, page_end=page_no))
                    continue
                if DIRECTION_RE.match(line) and len(line) <= 20 and "方向" in line:
                    current_module = line
                    blocks.append(ParsedBlock("section", heading=line, depth=3,
                                              module=current_module, page_start=page_no, page_end=page_no))
                    continue
                # legacy 模块标题（纯汉字关键词）
                if legacy and len(line) <= 30:
                    for key in LEGACY_MODULE_KEYS:
                        if key in line:
                            current_module = key
                            blocks.append(ParsedBlock("section", heading=line, depth=2,
                                                      module=current_module, page_start=page_no, page_end=page_no))
                            break
                if _is_heading(line):
                    d = _heading_depth(line)
                    blocks.append(ParsedBlock("section", heading=line, depth=d,
                                              module=current_module, page_start=page_no, page_end=page_no))
                else:
                    blocks.append(ParsedBlock("prose", text_plain=line, module=current_module,
                                              page_start=page_no, page_end=page_no))
            # 再处理表格
            tables = page.extract_tables()
            for ti, tbl in enumerate(tables, start=1):
                pt = _build_table(tbl, page_no, f"p{page_no}t{ti}", legacy)
                if not pt.is_course_table and not pt.rows:
                    continue
                blocks.append(ParsedBlock(
                    "table", heading=pt.headers[0] if pt.headers else "",
                    module=current_module, page_start=page_no, page_end=page_no,
                    table=pt, text_plain=_table_plain(pt),
                ))
        page_count = len(pdf.pages)
    return blocks, page_count


# ---------- DOCX ----------

def _parse_docx(path: str, legacy: bool) -> tuple[list[ParsedBlock], int]:
    import docx

    doc = docx.Document(path)
    blocks: list[ParsedBlock] = []
    current_module = ""
    for para in doc.paragraphs:
        t = para.text.strip()
        if not t:
            continue
        m = MODULE_TITLE_RE.match(t)
        if m:
            current_module = _clean_module(m.group(1))
            blocks.append(ParsedBlock("section", heading=t, depth=2, module=current_module))
            continue
        if _is_heading(t):
            blocks.append(ParsedBlock("section", heading=t, depth=_heading_depth(t), module=current_module))
        else:
            blocks.append(ParsedBlock("prose", text_plain=t, module=current_module))
    for ti, tbl in enumerate(doc.tables, start=1):
        rows = [[c.text.strip() for c in r.cells] for r in tbl.rows]
        pt = _build_table(rows, 1, f"t{ti}", legacy)
        blocks.append(ParsedBlock("table", module=current_module, table=pt, text_plain=_table_plain(pt)))
    return blocks, 1


# ---------- 表格处理 ----------

def _build_table(raw_rows: list[list[str]], page_no: int, table_no: str, legacy: bool) -> ParsedTable:
    if legacy:
        raw_rows = [[repair_digits(c) for c in r] for r in raw_rows]
    # 去空行、None，清理控制字符
    rows = [[_clean(c or "").strip() for c in r] for r in raw_rows]
    rows = [r for r in rows if any(r)]
    if not rows:
        return ParsedTable(table_no=table_no)

    # 表头：取前 1-2 行，合并换行
    headers = _normalize_headers(rows[0])
    header_count = 1
    if len(rows) >= 2 and _looks_like_second_header(rows[1], headers):
        headers = _merge_headers(headers, _normalize_headers(rows[1]))
        header_count = 2

    is_course = any("课程名称" in h or h == "课程名" for h in headers) and any(
        "学分" in h for h in headers
    )
    credit_col = None
    for i, h in enumerate(headers):
        if any(k in h for k in COL_HINTS["credit"]):
            credit_col = i
            break

    parsed_rows = []
    for r in rows[header_count:]:
        cells = list(r) + [""] * (len(headers) - len(r))
        cells = cells[: len(headers)]
        is_sub = _detect_subtotal(cells)
        parsed_rows.append(ParsedRow(cells=cells, page_no=page_no, is_subtotal=is_sub))

    return ParsedTable(table_no=table_no, headers=headers, rows=parsed_rows,
                       credit_col=credit_col, is_course_table=is_course)


def _normalize_headers(row: list[str]) -> list[str]:
    out = []
    for c in row:
        s = (c or "").replace("\n", "").replace(" ", "").strip()
        if s:
            out.append(s)
    return out


def _looks_like_second_header(row: list[str], headers: list[str]) -> bool:
    row_s = [c.replace("\n", "").strip() for c in row if c and c.strip()]
    if not row_s:
        return False
    joined = "".join(row_s)
    return any(k in joined for k in ["理论", "实践", "实验", "课外", "学时"])


def _merge_headers(h1: list[str], h2: list[str]) -> list[str]:
    merged = []
    for i in range(max(len(h1), len(h2))):
        a = h1[i] if i < len(h1) else ""
        b = h2[i] if i < len(h2) else ""
        merged.append((a + b) if (a and b and b not in a) else (a or b))
    return merged


def _detect_subtotal(row: list[str]) -> bool:
    for c in row:
        for kw in SUBTOTAL_KEYWORDS:
            if kw in c:
                return True
    return False


def _table_plain(pt: ParsedTable) -> str:
    head = " | ".join(pt.headers)
    body = "\n".join(" | ".join(r.cells) for r in pt.rows)
    return head + "\n" + body


def _is_heading(line: str) -> bool:
    if len(line) > 40:
        return False
    for _, pat in HEADING_PATTERNS:
        if pat.match(line):
            return True
    if len(line) <= 18 and not re.search(r"[。；，、：]$", line):
        if re.search(r"(体系|方案|要求|结构|安排|说明|原则|课程|模块|目标|条件)", line):
            return True
    return False


def _heading_depth(line: str) -> int:
    for depth, pat in HEADING_PATTERNS:
        if pat.match(line):
            return depth
    return 1
