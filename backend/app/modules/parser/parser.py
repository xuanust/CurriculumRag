"""结构感知的 PDF / DOCX 培养方案解析器（Y 坐标交错排序、R1-R4 表格规则与 CMap 修复）。

职责：
    将原始培养方案 PDF/DOCX 解析为带层级路径、页码、模块归属与结构化表格 JSON 的父块（`BlockDraft`）
    及解析问题清单（`IssueDraft`），并提供从课程设置表抽取标准课程主数据的工具函数。

输入 / 输出：
    - 输入：PDF/DOCX 文件路径、`doc_code` 及可选 `ParserProfile`。
    - 输出：`ParseResult`（含 `blocks`/`issues`/`page_count`/`stats`），以及 `extract_courses_from_blocks` 的课程字典列表。

上下游调用关系：
    - 上游依赖：`cmap_repair`（方正字体修复）、`rules`（YAML 规则合并）、`pdfplumber`、`pymupdf`、`python-docx`、`rapidfuzz`。
    - 下游调用方：`app.modules.admin.service`（文档入库解析）；`BlockDraft` 被 `chunker.py` 与 `retriever/index.py` 复用。
"""
from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from rapidfuzz import fuzz

from app.modules.parser.cmap_repair import build_pdf_font_char_map, repair_pdfplumber_page
from app.modules.parser.rules import ParserProfile, load_parser_profile

_CONTROL_SPACE_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f]+")
_MULTI_SPACE_RE = re.compile(r"[ \t\u3000]+")
_COURSE_CODE_RE = re.compile(r"^[A-Za-z0-9]{4,16}$")

# 标题层级正则（覆盖 §3.2.2 中文序号与 2020/2024 版 5.3.1 / 1.2 等多级数字编号）
_L1_CN_RE = re.compile(r"^([一二三四五六七八九十]+)\s*、\s*(.+)$")
_L1_NUM_RE = re.compile(r"^(\d{1,2})\s+([^\d\s].+)$")
_L1_DOT_RE = re.compile(r"^(\d{1,2})\.\s*([^\d\s].+)$")
_L1_CHAPTER_KWS = (
    "基本信息",
    "培养目标",
    "毕业要求",
    "课程体系",
    "课程设置",
    "辅修",
    "矩阵图",
    "拓扑",
)
_L2_CN_RE = re.compile(r"^[（(]([一二三四五六七八九十]+)[）)]\s*(.+)$")
_L2_NUM_RE = re.compile(r"^(\d{1,2}\.\d{1,2})\.?\s*(.+)$")
_L3_NUM_RE = re.compile(r"^(\d{1,2}\.\d{1,2}\.\d{1,2})\.?\s*(.+)$")
_L3_ITEM_RE = re.compile(r"^(\d{1,2})[\.、]\s*(.+)$")
_TABLE_TITLE_RE = re.compile(r"^[（(]?表\s*(\d+(?:-\d+)?)[）)]?\s*[：:．.]?\s*(.+)$")


@dataclass
class IssueDraft:
    """解析过程中捕获的异常/告警草稿（如缺表头、跨页疑似断表、纵向继承过长、模块冲突等）。"""

    page_no: int | None
    table_no: str | None
    issue_type: str
    severity: str = "medium"
    raw_snippet: str = ""
    detail: str = ""
    block_order_index: int | None = None


@dataclass
class BlockDraft:
    """文档逻辑父块草稿（章节标题/条款组/结构化表格），下游切片器按此生成子检索块。"""

    block_type: str  # section | table | clause_group
    block_no: str | None
    heading: str
    path: str
    depth: int
    page_start: int
    page_end: int
    order_index: int
    text_plain: str
    structured_json: dict[str, Any] | None = None
    char_start: int | None = None
    char_end: int | None = None
    module_code: str | None = None


@dataclass
class ParseResult:
    """单份培养方案解析结果聚合对象。"""

    blocks: list[BlockDraft] = field(default_factory=list)
    issues: list[IssueDraft] = field(default_factory=list)
    page_count: int = 0
    char_count: int = 0
    stats: dict[str, Any] = field(default_factory=dict)


def _clean_text(text: str | None) -> str:
    if not text:
        return ""
    s = _CONTROL_SPACE_RE.sub(" ", text)
    lines = [_MULTI_SPACE_RE.sub(" ", ln).strip() for ln in s.splitlines()]
    return "\n".join(ln for ln in lines if ln)


def _is_cjk_join_char(ch: str) -> bool:
    return ("\u4e00" <= ch <= "\u9fff") or ch in ("（", "）", "、", "：", "《", "》")


def _clean_cell(text: str | None) -> str:
    """清洗单元格内换行与多余空白：中文断行无缝拼接，英文/混合短语补单空格。"""
    if not text:
        return ""
    s = _CONTROL_SPACE_RE.sub(" ", text)
    s = _MULTI_SPACE_RE.sub(" ", s.replace("\r", "\n"))
    parts = [p.strip() for p in s.split("\n") if p.strip()]
    if not parts:
        return ""
    out = parts[0]
    for nxt in parts[1:]:
        if (_is_cjk_join_char(out[-1]) and _is_cjk_join_char(nxt[0])) or (
            len(out) <= 2 and len(nxt) <= 2
        ):
            out += nxt
        else:
            out += " " + nxt
    return out.strip()


def _is_numeric_like(val: str) -> bool:
    """判断单元格是否为数值型文本（兼容正负号、小数、百分比、周数及 `32+16` 学时表达式）。"""
    s = val.strip().replace("%", "").replace("周", "")
    if not s:
        return False
    return bool(re.fullmatch(r"[+-]?\d+(?:\.\d+)?(?:\+\d+(?:\.\d+)?)?", s))


def _is_subtotal_row(cells_list: list[str], subtotal_keywords: list[str]) -> bool:
    """检查前 4 列拼接后是否命中“小计/合计/总计”等关键词（去空格兼容“合 计”排版）。"""
    joined = "".join(c.replace(" ", "") for c in cells_list[:4])
    return any(kw.replace(" ", "") in joined for kw in subtotal_keywords)


def _is_banner_row(cells_list: list[str]) -> str | None:
    """识别整行仅含单一非数值长文本的横幅分组行（如实验班必修提示）。"""
    non_empty = [c.strip() for c in cells_list if c and c.strip()]
    if len(non_empty) == 1 and len(non_empty[0]) >= 3 and not _is_numeric_like(non_empty[0]):
        return non_empty[0]
    return None


def _normalize_header_name(name: str, field_alias: dict[str, str]) -> str:
    """按规则库的 `field_alias` 将不同叫法的表头列名统一为标准字段名。"""
    s = re.sub(r"\s+", "", name.strip())
    if s in field_alias:
        return field_alias[s]
    if name.strip() in field_alias:
        return field_alias[name.strip()]
    # 兜底：忽略别名键内部空格后再次精确比对
    for k, v in field_alias.items():
        if s == re.sub(r"\s+", "", k):
            return v
    return name.strip() or "列"


def _infer_module_from_heading(
    heading: str, module_map: dict[str, str]
) -> str | None:
    """从章节标题推断课程模块名：先剥离括号内“选修10学分”等修饰语再匹配关键字。"""
    clean = re.sub(r"[（(].*?[）)]", "", heading).strip()
    for kw, mod_name in module_map.items():
        if kw in clean:
            return mod_name
    return None


class Parser:
    """面向 PDF 与 DOCX 培养方案文档的结构感知解析器。"""

    def parse_document(
        self,
        file_path: Path | str,
        doc_code: str,
        profile: ParserProfile | None = None,
    ) -> ParseResult:
        """根据文件扩展名分发到 PDF 或 DOCX 解析流水线。"""
        path = Path(file_path)
        prof = profile or load_parser_profile(doc_code)
        ext = path.suffix.lower()
        if ext == ".pdf":
            return self._parse_pdf(path, prof)
        if ext == ".docx":
            return self._parse_docx(path, prof)
        raise ValueError(f"Unsupported file extension: {ext}")

    # ------------------------------------------------------------------
    # PDF Parsing
    # ------------------------------------------------------------------
    def _parse_pdf(self, path: Path, profile: ParserProfile) -> ParseResult:
        import pdfplumber  # lazy import to keep runtime memory low
        import pymupdf

        blocks: list[BlockDraft] = []
        issues: list[IssueDraft] = []
        ignore_res = [re.compile(pat) for pat in profile.ignore_line_patterns]

        fitz_doc = pymupdf.open(str(path))
        total_pages = len(fitz_doc)
        pdf_font_map = build_pdf_font_char_map(path)

        if profile.page_range and len(profile.page_range) == 2:
            p_start = max(1, int(profile.page_range[0]))
            p_end = min(total_pages, int(profile.page_range[1]))
        else:
            p_start, p_end = 1, total_pages

        full_text_chunks: list[str] = []
        full_char_cursor = 0

        # 跨页维护三级标题路径、当前模块与“排除章节”状态机
        l1, l2, l3 = "", "", ""
        current_module: str | None = None
        excluded_section = False
        excluded_section_level = 0
        pending_section_lines: list[str] = []
        pending_section_page_start: int | None = None
        pending_section_page_end: int | None = None
        last_table_block: BlockDraft | None = None
        last_table_bottom_ratio: float = 0.0
        last_table_header_names: list[str] | None = None
        table_counter = 0

        def current_path() -> str:
            parts = [p for p in (l1, l2, l3) if p]
            return " > ".join(parts) if parts else "正文"

        def flush_section() -> None:
            nonlocal pending_section_lines, pending_section_page_start, pending_section_page_end
            nonlocal full_char_cursor
            if not pending_section_lines:
                return
            text = "\n".join(pending_section_lines).strip()
            if not text:
                pending_section_lines = []
                return
            heading = l3 or l2 or l1 or "正文"
            depth = len([p for p in (l1, l2, l3) if p]) or 1
            c_start = full_char_cursor
            full_text_chunks.append(text)
            full_char_cursor += len(text) + 1
            c_end = full_char_cursor - 1
            btype = "clause_group" if len(pending_section_lines) >= 2 else "section"
            blocks.append(
                BlockDraft(
                    block_type=btype,
                    block_no=None,
                    heading=heading,
                    path=current_path(),
                    depth=depth,
                    page_start=pending_section_page_start or p_start,
                    page_end=pending_section_page_end or p_start,
                    order_index=len(blocks),
                    text_plain=text,
                    structured_json=None,
                    char_start=c_start,
                    char_end=c_end,
                    module_code=current_module,
                )
            )
            pending_section_lines = []
            pending_section_page_start = None
            pending_section_page_end = None

        total_extracted_chars = 0
        with pdfplumber.open(str(path)) as pdf:
            for pno in range(p_start, p_end + 1):
                page = pdf.pages[pno - 1]
                has_fbm = any(
                    "FzBookMaker" in (c.get("fontname", "") or "")
                    for c in page.chars
                )
                if profile.cmap_repair or has_fbm:
                    repair_pdfplumber_page(page, pdf_font_map)

                raw_page_text = page.extract_text() or ""
                total_extracted_chars += len(raw_page_text.strip())

                # 用 PyMuPDF 提取每行最大字号与页中位字号，辅助标题层级判定
                fitz_sizes = self._extract_fitz_line_sizes(fitz_doc[pno - 1])
                median_size = fitz_sizes.get("_median", 10.5)

                # 先用 pdfplumber 检测有框表格
                table_objs = page.find_tables(
                    table_settings={"vertical_strategy": profile.table_detect_strategy, "horizontal_strategy": profile.table_detect_strategy}
                )
                # 懒缓存 PyMuPDF 表格检测结果，仅在 R1/R2 告警时按需回退对比
                fitz_tables_cache: list[Any] | None = None

                table_bboxes = [t.bbox for t in table_objs]
                # 提取落在所有表格包围盒之外的文本行及其顶部 Y 坐标
                body_lines = self._extract_non_table_lines(page, table_bboxes, ignore_res)

                # 按垂直 Y 坐标统一交错排列文本行与表格，保证块顺序与人眼阅读顺序一致
                events: list[tuple[str, float, Any]] = []
                for y0, line_text in body_lines:
                    events.append(("line", y0, line_text))
                for ti, tobj in enumerate(table_objs):
                    events.append(("table", float(tobj.bbox[1]), (ti, tobj)))
                events.sort(key=lambda e: e[1])

                for kind, _y0, payload in events:
                    if kind == "line":
                        line = _clean_text(payload)
                        if not line:
                            continue

                        # 表注（注：/说明：/备注：等）紧跟前一张表时直接挂载为该表的 footnotes
                        if last_table_block is not None and any(
                            line.startswith(pfx) for pfx in profile.footnote_prefixes
                        ):
                            tbl_json = last_table_block.structured_json or {}
                            tbl_meta = tbl_json.setdefault("table", {})
                            footnotes = tbl_meta.setdefault("footnotes", [])
                            footnotes.append(line)
                            last_table_block.text_plain += f"\n{line}"
                            continue

                        # 结合正则编号与字号差异判定标题层级（并标记存在字号/正则冲突的疑似项）
                        h_level, h_no, h_title, ambiguous = self._classify_heading(
                            line, fitz_sizes, median_size
                        )
                        if h_level > 0:
                            flush_section()
                            last_table_block = None
                            if h_level <= 2:
                                last_table_header_names = None
                            if ambiguous:
                                issues.append(
                                    IssueDraft(
                                        page_no=pno,
                                        table_no=None,
                                        issue_type="heading_ambiguous",
                                        severity="low",
                                        raw_snippet=line[:120],
                                        detail=f"层级判定存在字号/正则冲突: L{h_level} {line[:60]}",
                                    )
                                )
                            # 章节级排除（如大类合订本中“网络空间安全专业核心课”）；
                            # 共享模块（通识/公共基础/专业类平台/创新创业等）予以豁免，避免误删公共课程。
                            head_main = re.split(r"[（(]", line, maxsplit=1)[0]
                            is_shared_module = any(
                                sk in head_main
                                for sk in (
                                    "公共基础",
                                    "通识教育",
                                    "专业类平台",
                                    "个性选修",
                                    "专业选修",
                                    "创新创业",
                                )
                            )
                            if (
                                not is_shared_module
                                and any(ex in line for ex in profile.exclude_sections)
                            ):
                                excluded_section = True
                                excluded_section_level = h_level
                                continue
                            # Exit excluded section when reaching a sibling/parent heading not excluded
                            if excluded_section and (
                                h_level <= excluded_section_level
                                or "创新创业" in line
                            ):
                                excluded_section = False
                                excluded_section_level = 0
                            if excluded_section:
                                continue

                            if h_level == 1:
                                l1, l2, l3 = line, "", ""
                                current_module = _infer_module_from_heading(
                                    line, profile.module_heading_map
                                )
                            elif h_level == 2:
                                l2, l3 = line, ""
                                inferred_mod = _infer_module_from_heading(
                                    line, profile.module_heading_map
                                )
                                if inferred_mod:
                                    current_module = inferred_mod
                            else:
                                l3 = line
                                inferred_mod = _infer_module_from_heading(
                                    line, profile.module_heading_map
                                )
                                if inferred_mod:
                                    current_module = inferred_mod
                            if "矩阵" in line:
                                current_module = None

                            pending_section_lines = [line]
                            pending_section_page_start = pno
                            pending_section_page_end = pno
                            continue

                        if excluded_section:
                            continue

                        # Check if a standalone line resets exclusion or updates module
                        if "创新创业教育课程" in line:
                            excluded_section = False
                            inferred_mod = _infer_module_from_heading(
                                line, profile.module_heading_map
                            )
                            if inferred_mod:
                                current_module = inferred_mod

                        if pending_section_page_start is None:
                            pending_section_page_start = pno
                        pending_section_page_end = pno
                        pending_section_lines.append(line)

                    else:
                        # Table event
                        if excluded_section:
                            last_table_block = None
                            continue

                        ti, tobj = payload
                        raw_grid = tobj.extract() or []
                        if len(raw_grid) < profile.min_table_rows or (
                            raw_grid and len(raw_grid[0]) < profile.min_table_cols
                        ):
                            continue

                        # 若 pdfplumber 解析出列数不匹配或学分列非数值异常，则回退尝试 PyMuPDF find_tables()；
                        # 仅在非 cmap_repair 文档中替换（因为 PyMuPDF 未经方正字符修复）且确实减少问题数时采用。
                        parsed_tbl, tbl_issues = self._process_table_grid(
                            raw_grid=raw_grid,
                            tobj=tobj,
                            page=page,
                            pno=pno,
                            profile=profile,
                            current_module=current_module,
                            inherited_header_names=last_table_header_names,
                        )
                        if any(
                            iss.issue_type in ("col_mismatch", "credit_not_numeric")
                            for iss in tbl_issues
                        ):
                            if fitz_tables_cache is None:
                                try:
                                    fitz_tables_cache = list(
                                        fitz_doc[pno - 1].find_tables()
                                    )
                                except Exception:
                                    fitz_tables_cache = []
                            if ti < len(fitz_tables_cache):
                                alt_grid = fitz_tables_cache[ti].extract() or []
                                if alt_grid and not profile.cmap_repair:
                                    alt_tbl, alt_issues = self._process_table_grid(
                                        raw_grid=alt_grid,
                                        tobj=None,
                                        page=page,
                                        pno=pno,
                                        profile=profile,
                                        current_module=current_module,
                                        inherited_header_names=last_table_header_names,
                                    )
                                    if len(alt_issues) < len(tbl_issues):
                                        parsed_tbl, tbl_issues = alt_tbl, alt_issues

                        # Skip graduation requirement matrices for cleaner SE knowledge base?
                        # Wait: keep matrices as structured tables too, just extract_courses skips them.
                        flush_section()

                        header_names = [h["name"] for h in parsed_tbl["header"]]
                        # R3 跨页续表拼接（3 项信号满足至少 2 项）：
                        #   sig1: 列数完全相同
                        #   sig2: 表头集合 token_set_ratio >= 90
                        #   sig3: 页首出现“续表/接上页”等关键字，或前表底边贴近页尾（>= continuation_bottom_ratio）
                        can_stitch = False
                        if last_table_block is not None and last_table_block.structured_json:
                            prev_tbl = last_table_block.structured_json["table"]
                            prev_names = [h["name"] for h in prev_tbl["header"]]
                            sig1 = len(prev_names) == len(header_names)
                            sig2 = (
                                fuzz.token_set_ratio(
                                    " ".join(prev_names), " ".join(header_names)
                                )
                                >= 90
                            )
                            page_txt_top = " ".join(
                                lt for _, lt in body_lines[:3]
                            )
                            sig3 = (
                                any(kw in page_txt_top for kw in profile.continuation_keywords)
                                or last_table_bottom_ratio
                                >= profile.continuation_bottom_ratio
                            )
                            if (
                                (int(sig1) + int(sig2) + int(sig3)) >= 2
                                and (
                                    pno == last_table_block.page_end + 1
                                    or (
                                        pno == last_table_block.page_end
                                        and parsed_tbl.get("repeated_header_banner") is False
                                    )
                                )
                            ):
                                can_stitch = True
                            elif sig1 and sig2 and pno - last_table_block.page_end == 1:
                                # 相邻页列数与表头一致但未触发第三项续表信号：
                                # 若不含重复表头且为课程编码表则直接拼接，否则记录低危疑点交由人工核验。
                                if parsed_tbl.get("repeated_header_banner") is False and (
                                    "课程编码" in header_names and "课程名称" in header_names
                                ):
                                    can_stitch = True
                                else:
                                    issues.append(
                                        IssueDraft(
                                            page_no=pno,
                                            table_no=parsed_tbl.get("table_no"),
                                            issue_type="page_break_suspect",
                                            severity="low",
                                            raw_snippet=" | ".join(header_names[:5]),
                                            detail="相邻页表格列数与表头一致但未触发续表拼接信号",
                                        )
                                    )

                        if can_stitch and last_table_block is not None:
                            prev_tbl = last_table_block.structured_json["table"]
                            next_row_no = (
                                max((r["row_no"] for r in prev_tbl["rows"]), default=0)
                                + 1
                            )
                            for r in parsed_tbl["rows"]:
                                r["row_no"] = next_row_no
                                next_row_no += 1
                                prev_tbl["rows"].append(r)
                            last_table_block.page_end = pno
                            last_table_block.text_plain = self._table_to_plain(
                                last_table_block.heading, prev_tbl
                            )
                            for iss in tbl_issues:
                                iss.block_order_index = last_table_block.order_index
                            issues.extend(tbl_issues)
                        else:
                            table_counter += 1
                            tno = parsed_tbl.get("table_no") or f"{pno}-{table_counter}"
                            parsed_tbl["table_no"] = tno
                            heading = l3 or l2 or l1 or f"表 {tno}"
                            order_idx = len(blocks)
                            tbl_text = self._table_to_plain(heading, parsed_tbl)
                            c_start = full_char_cursor
                            full_text_chunks.append(tbl_text)
                            full_char_cursor += len(tbl_text) + 1
                            c_end = full_char_cursor - 1
                            blk = BlockDraft(
                                block_type="table",
                                block_no=tno,
                                heading=heading,
                                path=current_path(),
                                depth=len([p for p in (l1, l2, l3) if p]) or 1,
                                page_start=pno,
                                page_end=pno,
                                order_index=order_idx,
                                text_plain=tbl_text,
                                structured_json={
                                    "block_type": "table",
                                    "heading": heading,
                                    "path": current_path(),
                                    "page_start": pno,
                                    "page_end": pno,
                                    "module_code": current_module,
                                    "table": parsed_tbl,
                                    "source": {
                                        "bbox": [round(float(x), 1) for x in tobj.bbox],
                                        "char_start": c_start,
                                        "char_end": c_end,
                                    },
                                },
                                char_start=c_start,
                                char_end=c_end,
                                module_code=current_module,
                            )
                            blocks.append(blk)
                            last_table_block = blk
                            last_table_header_names = header_names
                            for iss in tbl_issues:
                                iss.block_order_index = order_idx
                            issues.extend(tbl_issues)

                        last_table_bottom_ratio = float(tobj.bbox[3]) / max(
                            1.0, float(page.height)
                        )

        flush_section()
        fitz_doc.close()

        if total_extracted_chars < 50:
            issues.append(
                IssueDraft(
                    page_no=p_start,
                    table_no=None,
                    issue_type="no_text_layer",
                    severity="high",
                    raw_snippet="",
                    detail="PDF 无可提取文本层，疑似扫描件（当前版本不支持 OCR）",
                )
            )

        return ParseResult(
            blocks=blocks,
            issues=issues,
            page_count=total_pages,
            char_count=sum(len(b.text_plain) for b in blocks),
            stats={
                "blocks": len(blocks),
                "tables": sum(1 for b in blocks if b.block_type == "table"),
                "table_rows": sum(
                    len((b.structured_json or {}).get("table", {}).get("rows", []))
                    for b in blocks
                    if b.block_type == "table"
                ),
                "issues": {
                    "high": sum(1 for i in issues if i.severity == "high"),
                    "medium": sum(1 for i in issues if i.severity == "medium"),
                    "low": sum(1 for i in issues if i.severity == "low"),
                },
            },
        )

    def _extract_fitz_line_sizes(self, fitz_page: Any) -> dict[str, float]:
        """提取页面各文本行的最大字号及 `_median` 中位字号，供标题分类校验使用。"""
        sizes: list[float] = []
        line_size_map: dict[str, float] = {}
        try:
            d = fitz_page.get_text("dict")
            for blk in d.get("blocks", []):
                for ln in blk.get("lines", []):
                    spans = ln.get("spans", [])
                    if not spans:
                        continue
                    txt = "".join(sp.get("text", "") for sp in spans).strip()
                    max_sz = max(float(sp.get("size", 10.5)) for sp in spans)
                    if txt:
                        line_size_map[txt] = max_sz
                        sizes.append(max_sz)
        except Exception:
            pass
        if sizes:
            sizes_sorted = sorted(sizes)
            line_size_map["_median"] = sizes_sorted[len(sizes_sorted) // 2]
        else:
            line_size_map["_median"] = 10.5
        return line_size_map

    def _extract_non_table_lines(
        self,
        page: Any,
        table_bboxes: list[tuple[float, float, float, float]],
        ignore_res: list[re.Pattern[str]],
    ) -> list[tuple[float, str]]:
        """将落在表格包围盒外的 `page.chars` 按顶部 Y 坐标聚合成视觉文本行（3pt 分桶排序 + 4pt 聚行 + 4pt X 间隙补空格）。"""

        def inside_any_table(ch: dict[str, Any]) -> bool:
            cx = (float(ch["x0"]) + float(ch["x1"])) / 2.0
            cy = (float(ch["top"]) + float(ch["bottom"])) / 2.0
            for x0, y0, x1, y1 in table_bboxes:
                if (x0 - 2) <= cx <= (x1 + 2) and (y0 - 2) <= cy <= (y1 + 2):
                    return True
            return False

        outside = [ch for ch in page.chars if not inside_any_table(ch)]
        if not outside:
            return []

        outside.sort(key=lambda c: (round(float(c["top"]) / 3.0), float(c["x0"])))
        lines: list[tuple[float, list[dict[str, Any]]]] = []
        for ch in outside:
            top = float(ch["top"])
            if not lines or abs(top - lines[-1][0]) > 4.0:
                lines.append((top, [ch]))
            else:
                lines[-1][1].append(ch)

        out: list[tuple[float, str]] = []
        for top, chars in lines:
            chars.sort(key=lambda c: float(c["x0"]))
            buf: list[str] = []
            prev_x1: float | None = None
            for ch in chars:
                if prev_x1 is not None and (float(ch["x0"]) - prev_x1) > 4.0:
                    buf.append(" ")
                buf.append(ch.get("text", ""))
                prev_x1 = float(ch["x1"])
            txt = _clean_text("".join(buf))
            if not txt:
                continue
            if any(r.search(txt) for r in ignore_res):
                continue
            out.append((top, txt))
        return out

    def _classify_heading(
        self, line: str, fitz_sizes: dict[str, float], median_size: float
    ) -> tuple[int, str | None, str, bool]:
        """综合编号正则、文本长度与字号差异识别 1-3 级标题及表题，返回 `(层级, 编号, 标题, 是否存疑)`。"""
        # 超过 85 字符通常为正文长句而非标题
        if len(line) > 85:
            return (0, None, line, False)
        if _L3_NUM_RE.match(line):
            m = _L3_NUM_RE.match(line)
            return (3, m.group(1), m.group(2), False)
        if _L2_NUM_RE.match(line):
            m = _L2_NUM_RE.match(line)
            return (2, m.group(1), m.group(2), False)
        if _L1_CN_RE.match(line):
            m = _L1_CN_RE.match(line)
            return (1, m.group(1), m.group(2), False)
        if _L2_CN_RE.match(line):
            m = _L2_CN_RE.match(line)
            return (2, m.group(1), m.group(2), False)
        if _L1_NUM_RE.match(line):
            m = _L1_NUM_RE.match(line)
            num_str = m.group(1)
            title = m.group(2)
            # 排除“1 门”“2 学分”等普通数量条目，防止误判为一级章节
            if int(num_str) <= 12 and not title.startswith(("学分", "门", "周")):
                sz = fitz_sizes.get(line, median_size)
                ambiguous = sz < median_size - 0.5
                return (1, num_str, title, ambiguous)
        if _L1_DOT_RE.match(line):
            m = _L1_DOT_RE.match(line)
            num_str = m.group(1)
            title = m.group(2)
            sz = fitz_sizes.get(line, median_size)
            if int(num_str) <= 12 and (
                any(kw in title for kw in _L1_CHAPTER_KWS)
                or (len(title) <= 22 and sz >= median_size + 0.5)
            ):
                return (1, num_str, title, False)
        if _TABLE_TITLE_RE.match(line):
            m = _TABLE_TITLE_RE.match(line)
            return (3, m.group(1), m.group(2), False)
        return (0, None, line, False)

    def _process_table_grid(
        self,
        raw_grid: list[list[str | None]],
        tobj: Any | None,
        page: Any,
        pno: int,
        profile: ParserProfile,
        current_module: str | None,
        inherited_header_names: list[str] | None,
    ) -> tuple[dict[str, Any], list[IssueDraft]]:
        issues: list[IssueDraft] = []
        grid = [[_clean_cell(c) for c in row] for row in raw_grid]
        if not grid:
            return ({"table_no": None, "header": [], "rows": [], "footnotes": []}, issues)

        ncols = max(len(r) for r in grid)
        for r in grid:
            if len(r) < ncols:
                r.extend([""] * (ncols - len(r)))

        # 首行若为横幅分组行（如“软件工程卓越计划实验班个性选修课必修以下三门课程”），记录为子模块/备注并跳过表头检测
        data_start = 0
        banner_sub_module: str | None = None
        banner0 = _is_banner_row(grid[0])
        if banner0 is not None:
            banner_sub_module = banner0
            data_start = 1

        # R1：表头识别与两行复合表头合并（支持跨页无表头续表继承上级表头）
        header_rows_count = 1
        repeated_header_banner = False
        if data_start < len(grid):
            row0 = grid[data_start]
            numeric_cnt = sum(1 for c in row0 if _is_numeric_like(c))
            if banner0 is not None and inherited_header_names and len(inherited_header_names) == ncols:
                raw_header_names = list(inherited_header_names)
                header_rows_count = 0
            elif numeric_cnt >= 2:
                # 数据首行已含多个数值，说明当前页缺少表头：优先继承前表表头，否则标记高危 header_missing
                if inherited_header_names and len(inherited_header_names) == ncols:
                    raw_header_names = list(inherited_header_names)
                    header_rows_count = 0
                else:
                    raw_header_names = [f"列{i+1}" for i in range(ncols)]
                    header_rows_count = 0
                    issues.append(
                        IssueDraft(
                            page_no=pno,
                            table_no=None,
                            issue_type="header_missing",
                            severity="high",
                            raw_snippet=" | ".join(row0[:5]),
                            detail="表格首行含多个数值且无上级表头可继承",
                        )
                    )
            else:
                # 若第二行不含数值且非横幅行，视为子表头（如“学时-理论 / 学时-实验”），横向传播合并单元格父名后拼接
                raw_header_names = list(row0)
                if (data_start + 1) < len(grid) and profile.header_max_rows >= 2:
                    row1 = grid[data_start + 1]
                    r1_num = sum(1 for c in row1 if _is_numeric_like(c))
                    r1_nonempty = [c for c in row1 if c]
                    if r1_num == 0 and r1_nonempty and not _is_banner_row(row1):
                        # 横向继承第 0 行合并单元格的父表头标签
                        carried = ""
                        merged_names: list[str] = []
                        for ci in range(ncols):
                            top_lbl = row0[ci] or carried
                            if row0[ci]:
                                carried = row0[ci]
                            sub_lbl = row1[ci]
                            if sub_lbl and top_lbl and sub_lbl != top_lbl:
                                merged_names.append(f"{top_lbl}-{sub_lbl}")
                            else:
                                merged_names.append(sub_lbl or top_lbl)
                        raw_header_names = merged_names
                        header_rows_count = 2
                repeated_header_banner = True

        norm_headers = [
            _normalize_header_name(h, profile.field_alias) for h in raw_header_names
        ]
        # 对归一后重名的表头追加 `_2`/`_3` 后缀，避免字典键覆盖丢列
        seen_h: dict[str, int] = {}
        unique_headers: list[str] = []
        for h in norm_headers:
            cnt = seen_h.get(h, 0) + 1
            seen_h[h] = cnt
            unique_headers.append(h if cnt == 1 else f"{h}_{cnt}")

        header_objs = [
            {"col": idx, "name": name, "span": 1}
            for idx, name in enumerate(unique_headers)
        ]

        # R2：准备单元格几何包围盒，用于区分“纵向合并继承”与“被左侧单元格横向覆盖的空槽”
        data_rows_raw = grid[data_start + header_rows_count :]
        rows_out: list[dict[str, Any]] = []
        active_sub_module = current_module or banner_sub_module
        sub_direction_note: str | None = banner_sub_module if current_module and banner_sub_module else None
        skip_excluded_rows = bool(
            banner_sub_module and any(m in banner_sub_module for m in profile.exclude_row_markers)
        )
        prev_values: list[str] = [""] * ncols
        inherited_streak: list[int] = [0] * ncols

        row_bboxes = []
        col_left_x: list[float] = []
        col_mid_x: list[float] = []
        all_tbl_cells: list[tuple[float, float, float, float]] = []
        if tobj is not None and hasattr(tobj, "rows"):
            row_bboxes = tobj.rows[data_start + header_rows_count :]
            all_tbl_cells = list(getattr(tobj, "cells", []) or [])
            if hasattr(tobj, "columns"):
                col_left_x = [float(col.bbox[0]) for col in tobj.columns[:ncols]]
                col_mid_x = [
                    (float(col.bbox[0]) + float(col.bbox[2])) / 2.0
                    for col in tobj.columns[:ncols]
                ]

        for ri, row_cells in enumerate(data_rows_raw):
            if len(row_cells) != ncols:
                issues.append(
                    IssueDraft(
                        page_no=pno,
                        table_no=None,
                        issue_type="col_mismatch",
                        severity="medium",
                        raw_snippet=" | ".join(row_cells[:5]),
                        detail=f"第{ri+1}行实际列数 {len(row_cells)} != 表头列数 {ncols}",
                    )
                )

            joined_row = " ".join(c for c in row_cells if c)
            if not joined_row:
                continue

            banner = _is_banner_row(row_cells)
            if banner is not None:
                if any(marker in banner for marker in profile.exclude_row_markers):
                    skip_excluded_rows = True
                else:
                    skip_excluded_rows = False
                    active_sub_module = current_module or banner
                    sub_direction_note = banner if current_module else None
                continue

            # 行级排除（如共享大类表中的“网络空间安全卓越计划方向修以下三门课程”区块）
            if any(marker in joined_row for marker in profile.exclude_row_markers):
                skip_excluded_rows = True
                continue
            if skip_excluded_rows:
                continue

            # 小计行判定：学分汇总总表（无课程编码/名称且含“课程体系”）里的“总计”代表毕业总学分要求，
            # 不能标为“非要求学分”的小计行，因此显式豁免。
            is_sub = _is_subtotal_row(row_cells, profile.subtotal_keywords)
            is_credit_summary_tbl = (
                "课程编码" not in unique_headers
                and "课程名称" not in unique_headers
                and any("课程体系" in h for h in unique_headers)
            )
            if is_sub and is_credit_summary_tbl and "总计" in joined_row and "小计" not in joined_row:
                is_sub = False
            cells_dict: dict[str, str] = {}
            inherited_fields: list[str] = []

            row_y_mid: float | None = None
            if ri < len(row_bboxes) and getattr(row_bboxes[ri], "bbox", None):
                rb = row_bboxes[ri].bbox
                row_y_mid = (float(rb[1]) + float(rb[3])) / 2.0

            for ci in range(ncols):
                col_name = unique_headers[ci]
                val = row_cells[ci]
                is_horiz_covered = False
                is_merged_cell = (
                    ri < len(row_bboxes)
                    and ci < len(row_bboxes[ri].cells)
                    and row_bboxes[ri].cells[ci] is None
                )
                # 二维横向覆盖检查：若空槽中心被左侧更宽的合并单元格（bx0 < target_x0 - 3）覆盖，
                # 说明它是横向合并而非纵向合并，绝不能从上一行错误继承字段值。
                if is_merged_cell and ci < len(col_left_x):
                    target_x0 = col_left_x[ci]
                    if row_y_mid is not None and ci < len(col_mid_x) and all_tbl_cells:
                        cx = col_mid_x[ci]
                        for bx0, by0, bx1, by1 in all_tbl_cells:
                            if bx0 <= cx <= bx1 and by0 <= row_y_mid <= by1:
                                if float(bx0) < target_x0 - 3.0:
                                    is_horiz_covered = True
                                break
                    if not is_horiz_covered:
                        for k in range(ci - 1, -1, -1):
                            if k < len(row_bboxes[ri].cells) and row_bboxes[ri].cells[k] is not None:
                                if float(row_bboxes[ri].cells[k][2]) > target_x0 + 2.0:
                                    is_horiz_covered = True
                                break

                # 纵向合并继承：仅在空值、属合并槽、未被横向覆盖且非小计行时沿用上一行值；
                # 非分组列连续继承超过 5 行时告警（防范误吸表内噪声/合并识别失真）。
                if (
                    not val
                    and is_merged_cell
                    and not is_horiz_covered
                    and prev_values[ci]
                    and not is_sub
                ):
                    val = prev_values[ci]
                    inherited_fields.append(col_name)
                    inherited_streak[ci] += 1
                    is_grouping_col = any(
                        col_name.startswith(g)
                        for g in (
                            "备注",
                            "课程体系",
                            "模块",
                            "类别",
                            "通用标准课程类别",
                            "培养目标",
                            "素质要求",
                        )
                    ) or (current_module is None and ci == 0)
                    if inherited_streak[ci] == 6 and not is_grouping_col:
                        issues.append(
                            IssueDraft(
                                page_no=pno,
                                table_no=None,
                                issue_type="merged_ambiguous",
                                severity="high",
                                raw_snippet=f"{col_name}={val}",
                                detail=f"列「{col_name}」纵向合并继承连续超过 5 行",
                            )
                        )
                else:
                    prev_values[ci] = val
                    inherited_streak[ci] = 0
                cells_dict[col_name] = val

            if sub_direction_note and "备注" in cells_dict and not cells_dict["备注"]:
                cells_dict["备注"] = sub_direction_note

            row_entry: dict[str, Any] = {
                "row_no": len(rows_out) + 1,
                "page": pno,
                "cells": cells_dict,
                "inherited_fields": inherited_fields,
                "is_subtotal": is_sub,
                "module_code": active_sub_module,
            }
            if is_sub:
                row_entry["subtotal_note"] = "本组列出的课程学分之和，非要求学分"
            rows_out.append(row_entry)

        # 学分列数值完整性校验：非数值占比超过 20% 视为疑似错列/解析失败（触发 PyMuPDF 备选解析）
        if "学分" in unique_headers and rows_out:
            credit_vals = [
                r["cells"].get("学分", "").strip()
                for r in rows_out
                if r["cells"].get("学分", "").strip()
            ]
            if credit_vals:
                bad = [
                    v
                    for v in credit_vals
                    if not _is_numeric_like(v)
                    and not re.search(r"\d+(?:\.\d+)?\s*学分", v)
                ]
                if len(bad) / len(credit_vals) > 0.20:
                    issues.append(
                        IssueDraft(
                            page_no=pno,
                            table_no=None,
                            issue_type="credit_not_numeric",
                            severity="high",
                            raw_snippet=", ".join(bad[:5]),
                            detail=f"学分列非数值占比 {len(bad)}/{len(credit_vals)} > 20%",
                        )
                    )

        return (
            {
                "table_no": None,
                "header": header_objs,
                "rows": rows_out,
                "footnotes": [],
                "repeated_header_banner": repeated_header_banner,
            },
            issues,
        )

    def _table_to_plain(self, heading: str, table_dict: dict[str, Any]) -> str:
        """将结构化表格渲染为可供展示和固定长度基线切片复用的纯文本快照。"""
        lines = [heading]
        headers = [h["name"] for h in table_dict.get("header", [])]
        if headers:
            lines.append(" | ".join(headers))
        for r in table_dict.get("rows", []):
            cells = r.get("cells", {})
            vals = [f"{k}:{v}" for k, v in cells.items() if v]
            if vals:
                prefix = "[小计] " if r.get("is_subtotal") else ""
                lines.append(prefix + "；".join(vals))
        for fn in table_dict.get("footnotes", []):
            lines.append(fn)
        return "\n".join(lines)

    # ------------------------------------------------------------------
    # DOCX Parsing
    # ------------------------------------------------------------------
    def _parse_docx(self, path: Path, profile: ParserProfile) -> ParseResult:
        """按文档 XML 节点真实顺序交错遍历 DOCX 段落与表格（复用 R1/R2 表格处理逻辑）。"""
        import docx  # lazy import

        doc = docx.Document(str(path))
        blocks: list[BlockDraft] = []
        issues: list[IssueDraft] = []

        l1, l2, l3 = "", "", ""
        current_module: str | None = None
        pending_lines: list[str] = []
        char_cursor = 0
        table_counter = 0

        def current_path() -> str:
            parts = [p for p in (l1, l2, l3) if p]
            return " > ".join(parts) if parts else "正文"

        def flush_sec() -> None:
            nonlocal pending_lines, char_cursor
            if not pending_lines:
                return
            text = "\n".join(pending_lines).strip()
            if not text:
                pending_lines = []
                return
            c_start = char_cursor
            char_cursor += len(text) + 1
            blocks.append(
                BlockDraft(
                    block_type="clause_group" if len(pending_lines) >= 2 else "section",
                    block_no=None,
                    heading=l3 or l2 or l1 or "正文",
                    path=current_path(),
                    depth=len([p for p in (l1, l2, l3) if p]) or 1,
                    page_start=1,
                    page_end=1,
                    order_index=len(blocks),
                    text_plain=text,
                    char_start=c_start,
                    char_end=char_cursor - 1,
                    module_code=current_module,
                )
            )
            pending_lines = []

        # 按 body 子元素原始顺序交错遍历段落（CT_P）与表格（CT_Tbl），避免 python-docx 分别读取丢失相对位置
        from docx.oxml.table import CT_Tbl
        from docx.oxml.text.paragraph import CT_P
        from docx.table import Table
        from docx.text.paragraph import Paragraph

        for child in doc.element.body.iterchildren():
            if isinstance(child, CT_P):
                para = Paragraph(child, doc)
                txt = _clean_text(para.text)
                if not txt:
                    continue
                style_name = (para.style.name if para.style else "") or ""
                if style_name.startswith("Heading 1"):
                    flush_sec()
                    l1, l2, l3 = txt, "", ""
                    current_module = _infer_module_from_heading(txt, profile.module_heading_map) or current_module
                    pending_lines = [txt]
                elif style_name.startswith("Heading 2"):
                    flush_sec()
                    l2, l3 = txt, ""
                    current_module = _infer_module_from_heading(txt, profile.module_heading_map) or current_module
                    pending_lines = [txt]
                elif style_name.startswith("Heading 3"):
                    flush_sec()
                    l3 = txt
                    current_module = _infer_module_from_heading(txt, profile.module_heading_map) or current_module
                    pending_lines = [txt]
                else:
                    h_lvl, _, _, _ = self._classify_heading(txt, {}, 10.5)
                    if h_lvl == 1:
                        flush_sec()
                        l1, l2, l3 = txt, "", ""
                        current_module = _infer_module_from_heading(txt, profile.module_heading_map) or current_module
                        pending_lines = [txt]
                    elif h_lvl == 2:
                        flush_sec()
                        l2, l3 = txt, ""
                        current_module = _infer_module_from_heading(txt, profile.module_heading_map) or current_module
                        pending_lines = [txt]
                    else:
                        pending_lines.append(txt)
            elif isinstance(child, CT_Tbl):
                flush_sec()
                tbl = Table(child, doc)
                raw_grid = [[c.text for c in r.cells] for r in tbl.rows]
                if len(raw_grid) < profile.min_table_rows:
                    continue
                parsed_tbl, tbl_issues = self._process_table_grid(
                    raw_grid=raw_grid,
                    tobj=None,
                    page=None,
                    pno=1,
                    profile=profile,
                    current_module=current_module,
                    inherited_header_names=None,
                )
                table_counter += 1
                tno = f"D-{table_counter}"
                parsed_tbl["table_no"] = tno
                heading = l3 or l2 or l1 or f"表 {tno}"
                tbl_text = self._table_to_plain(heading, parsed_tbl)
                c_start = char_cursor
                char_cursor += len(tbl_text) + 1
                order_idx = len(blocks)
                blocks.append(
                    BlockDraft(
                        block_type="table",
                        block_no=tno,
                        heading=heading,
                        path=current_path(),
                        depth=len([p for p in (l1, l2, l3) if p]) or 1,
                        page_start=1,
                        page_end=1,
                        order_index=order_idx,
                        text_plain=tbl_text,
                        structured_json={
                            "block_type": "table",
                            "heading": heading,
                            "path": current_path(),
                            "page_start": 1,
                            "page_end": 1,
                            "module_code": current_module,
                            "table": parsed_tbl,
                            "source": {"char_start": c_start, "char_end": char_cursor - 1},
                        },
                        char_start=c_start,
                        char_end=char_cursor - 1,
                        module_code=current_module,
                    )
                )
                for iss in tbl_issues:
                    iss.block_order_index = order_idx
                issues.extend(tbl_issues)

        flush_sec()
        return ParseResult(
            blocks=blocks,
            issues=issues,
            page_count=1,
            char_count=sum(len(b.text_plain) for b in blocks),
            stats={
                "blocks": len(blocks),
                "tables": sum(1 for b in blocks if b.block_type == "table"),
                "table_rows": sum(
                    len((b.structured_json or {}).get("table", {}).get("rows", []))
                    for b in blocks
                    if b.block_type == "table"
                ),
                "issues": {
                    "high": sum(1 for i in issues if i.severity == "high"),
                    "medium": sum(1 for i in issues if i.severity == "medium"),
                    "low": sum(1 for i in issues if i.severity == "low"),
                },
            },
        )


def _parse_credit_float(raw: str | None) -> float | None:
    if not raw:
        return None
    m = re.search(r"\d+(?:\.\d+)?", raw.strip())
    return float(m.group(0)) if m else None


def _parse_hours(raw: str | None) -> tuple[int | None, int | None]:
    """解析学时字符串（如 `32+16` 拆为理论/实验学时，“周”制实践课返回 `(None, None)`）。"""
    if not raw:
        return (None, None)
    s = raw.strip()
    if "+" in s:
        parts = s.split("+", 1)
        lec = int(m.group(0)) if (m := re.search(r"\d+", parts[0])) else None
        lab = int(m.group(0)) if (m := re.search(r"\d+", parts[1])) else None
        return (lec, lab)
    if "周" in s:
        return (None, None)
    m = re.search(r"\d+", s)
    return (int(m.group(0)) if m else None, None)


def extract_courses_from_blocks(
    blocks: list[BlockDraft],
    major: str,
    grade: int,
) -> tuple[list[dict[str, Any]], list[IssueDraft]]:
    """严格从课程设置表（同时含“课程编码”和“课程名称”）抽取标准课程记录，跳过矩阵图、学分总表与小计行。"""
    courses_by_code: dict[str, dict[str, Any]] = {}
    conflicts: list[IssueDraft] = []

    for blk in blocks:
        if blk.block_type != "table" or not blk.structured_json:
            continue
        tbl = blk.structured_json.get("table") or {}
        headers = {h["name"] for h in tbl.get("header", [])}
        if "课程编码" not in headers or "课程名称" not in headers:
            continue

        for row in tbl.get("rows", []):
            if row.get("is_subtotal"):
                continue
            cells = row.get("cells") or {}
            code = (cells.get("课程编码") or "").strip()
            name = (cells.get("课程名称") or "").strip()
            if not code or not name or not _COURSE_CODE_RE.match(code):
                continue

            credit = _parse_credit_float(cells.get("学分"))
            lec = _parse_credit_float(cells.get("学时-理论"))
            lab = _parse_credit_float(cells.get("学时-实验") or cells.get("学时-实践实验"))
            if lec is None and lab is None and cells.get("总学时"):
                lec_i, lab_i = _parse_hours(cells.get("总学时"))
            else:
                lec_i = int(lec) if lec is not None else None
                lab_i = int(lab) if lab is not None else None

            mod = row.get("module_code") or blk.module_code or ""
            # 若原表未单列“课程性质”，则依据表标题与模块名启发式补标必修/选修
            ctype = cells.get("课程性质") or None
            if not ctype:
                hint = f"{blk.heading} {mod}"
                if "必修" in hint:
                    ctype = "必修"
                elif "选修" in hint or "核心" in hint:
                    ctype = "选修"

            entry = {
                "course_code": code,
                "course_name_std": name,
                "credit": credit,
                "hours_lecture": lec_i,
                "hours_lab": lab_i,
                "course_type": ctype,
                "module_code": mod or None,
                "open_semester": (cells.get("开课学期") or "").strip() or None,
                "prerequisites": json.dumps([], ensure_ascii=False),
                "major": major,
                "grade": grade,
                "block_order_index": blk.order_index,
                "page_no": row.get("page") or blk.page_start,
                "row_no": row.get("row_no"),
            }
            if code in courses_by_code:
                prev = courses_by_code[code]
                if prev.get("module_code") != entry.get("module_code"):
                    conflicts.append(
                        IssueDraft(
                            page_no=entry["page_no"],
                            table_no=tbl.get("table_no"),
                            issue_type="course_module_conflict",
                            severity="medium",
                            raw_snippet=f"{code} {name}",
                            detail=f"课程 {code} 在同年级出现多个模块归属: {prev.get('module_code')} vs {entry.get('module_code')}",
                            block_order_index=blk.order_index,
                        )
                    )
                continue
            courses_by_code[code] = entry

    return list(courses_by_code.values()), conflicts
