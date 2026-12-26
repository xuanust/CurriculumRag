"""学院级培养方案合订本 PDF 自动拆分与解析规则文件生成模块。

职责：
    扫描多专业合订 PDF，识别各独立专业页段或共享“大类”页段，输出按专业拆分的入库规格，
    并为缺失覆盖配置的 `doc_code` 自动生成 YAML 规则文件（含页码范围、CMap 修复开关及跨专业排除项）。

输入 / 输出：
    - 输入：学院级 PDF 文件路径或包含 `*培养方案*.pdf` 的文档目录。
    - 输出：单专业解析规格字典列表（含 `doc_code`/`major`/`grade`/`page_range` 等）以及磁盘上的 `{doc_code}.yaml`。

上下游调用关系：
    - 上游依赖：`app.core.config.get_settings`、`app.modules.parser.cmap_repair`、`pdfplumber`、`yaml`。
    - 下游调用方：入库发现流程及 `app.modules.admin.service`（复用 `MAJOR_CODE_MAP`）。
"""
from __future__ import annotations

import hashlib
import re
from pathlib import Path
from typing import Any

import pdfplumber
import yaml

from app.core.config import get_settings
from app.modules.parser.cmap_repair import build_pdf_font_char_map, repair_pdfplumber_page

MAJOR_CODE_MAP: dict[str, str] = {
    "软件工程": "SE",
    "网络空间安全": "CYBER",
    "新闻学": "JOUR",
    "广播电视学": "RTV",
    "广告学": "ADV",
    "播音与主持艺术": "BC",
    "计算机科学与技术": "CS",
    "人工智能": "AI",
    "数据科学与大数据技术": "DS",
    "物联网工程": "IOT",
    "信息安全": "INFOSEC",
    "电子信息工程": "EE",
    "通信工程": "CE",
    "自动化": "AUTO",
}

# 排除正文引用、图标项目符号与方正未修复引号开头的行，防止误识别为专业章节封面标题
_STANDALONE_PLAN_RE = re.compile(
    r"^(?!◇|※|《|\"|!)([一-龥A-Za-z0-9·]{2,20})专业(?:\s*(?:20\d{2})\s*版)?\s*培养方案"
)
_CLASS_PLAN_RE = re.compile(
    r"^(?!◇|※|《|\"|!)([一-龥A-Za-z0-9ⅡI]{2,20}类)(?:专业)?\s*(?:(20\d{2})\s*版)?\s*培养方案"
)
_SUB_MAJOR_RE = re.compile(
    r"^1\.([2-9])\s*([一-龥]{2,16})专业[（(]"
)
_YEAR_RE = re.compile(r"(20(?:19|20|21|22|23|24|25|26))")


def resolve_major_code(major: str) -> str:
    """将中文专业名映射为稳定英文代码；未登记专业用 SHA-1 前 4 位生成确定性编码。"""
    if major in MAJOR_CODE_MAP:
        return MAJOR_CODE_MAP[major]
    digest = hashlib.sha1(major.encode("utf-8")).hexdigest()[:4].upper()
    return f"MAJ{digest}"


def _infer_year(text: str, filename: str) -> int:
    """从页首文本或文件名推断版本年份，并归一为学校现有的 2020 版 / 2024 版两大口径。"""
    m = _YEAR_RE.search(text) or _YEAR_RE.search(filename)
    if m:
        yr = int(m.group(1))
        return 2020 if yr <= 2022 else 2024
    return 2024


def split_college_pdf(pdf_path: Path | str) -> list[dict[str, Any]]:
    """扫描学院合订本 PDF 并切分为单专业培养方案解析规格列表。

    同时兼容两类版式：
    1. 独立专业页段（如 2024 版合订本，每个专业拥有独立的起止页）。
    2. 共享大类页段（如 2020 版“电子信息类”，多个子专业共用同一页段，需靠排除规则隔离）。
    """
    path = Path(pdf_path)
    font_map = build_pdf_font_char_map(path)
    default_grade = _infer_year("", path.name)

    page_lines: list[list[str]] = []
    page_has_fbm: list[bool] = []
    with pdfplumber.open(str(path)) as pdf:
        for page in pdf.pages:
            has_fbm = any(
                "FzBookMaker" in (c.get("fontname", "") or "") for c in page.chars
            )
            page_has_fbm.append(has_fbm)
            # 先修复方正字体字形再提文本，否则标题里的年份与“培养方案”可能乱码导致漏切
            if has_fbm:
                repair_pdfplumber_page(page, font_map)
            txt = page.extract_text() or ""
            page_lines.append([ln.strip() for ln in txt.splitlines() if ln.strip()])

    total_pages = len(page_lines)
    markers: list[dict[str, Any]] = []

    for idx, lines in enumerate(page_lines):
        pno = idx + 1
        head_lines = lines[:12]
        if any(ln in ("目 录", "目录") for ln in head_lines[:5]):
            continue
        for ln in head_lines:
            # 跳过页眉及带省略号点线的目录行，防止把目录里的专业标题当作正文起始页
            if "……" in ln or ".." in ln or ln.startswith(("◇", "※", "《", "\"", "!")):
                continue
            m_cls = _CLASS_PLAN_RE.match(ln)
            if m_cls:
                yr = int(m_cls.group(2)) if m_cls.group(2) else default_grade
                markers.append(
                    {"kind": "class", "start_page": pno, "name": m_cls.group(1), "grade": yr}
                )
                break
            m_maj = _STANDALONE_PLAN_RE.match(ln)
            if m_maj and "本科" not in m_maj.group(1) and "类" not in m_maj.group(1):
                yr = _infer_year(" ".join(head_lines), path.name)
                markers.append(
                    {"kind": "single", "start_page": pno, "name": m_maj.group(1), "grade": yr}
                )
                break

    if not markers:
        return []

    specs: list[dict[str, Any]] = []
    for i, mk in enumerate(markers):
        p_start = mk["start_page"]
        p_end = (markers[i + 1]["start_page"] - 1) if (i + 1 < len(markers)) else total_pages
        # 裁掉相邻专业之间的尾部空白分隔页（仅剩页码等 1 行文本）
        while p_end > p_start and len(page_lines[p_end - 1]) <= 1:
            p_end -= 1

        grade = mk["grade"]
        eff_ym = f"{grade:04d}-09"
        has_fbm = any(page_has_fbm[p_start - 1 : p_end])

        if mk["kind"] == "single":
            major = mk["name"]
            mcode = resolve_major_code(major)
            doc_code = f"{mcode}-{grade}-PLAN-v1"
            specs.append(
                {
                    "path": path,
                    "doc_code": doc_code,
                    "title": f"{major}专业培养方案（{grade}版）",
                    "major": major,
                    "grade": grade,
                    "effective_from_ym": eff_ym,
                    "is_answerable": 1,
                    "page_range": [p_start, p_end],
                    "cmap_repair": has_fbm,
                    "exclude_sections": ["辅修"],
                }
            )
        else:
            # 共享大类合订本：从起始两页的第 1 节（1.2/1.3...）枚举全部子专业，
            # 为每个子专业自动生成排除其余兄弟专业章节及“卓越计划”行的规则，避免课程串专业。
            sub_majors: list[str] = []
            for p in range(p_start - 1, min(p_end, p_start + 1)):
                for ln in page_lines[p]:
                    sm = _SUB_MAJOR_RE.match(ln)
                    if sm:
                        m_name = sm.group(2).strip()
                        if m_name not in sub_majors:
                            sub_majors.append(m_name)

            for major in sub_majors:
                mcode = resolve_major_code(major)
                doc_code = f"{mcode}-{grade}-PLAN-v1"
                others = [o for o in sub_majors if o != major]
                excl_secs: list[str] = ["辅修"]
                excl_rows: list[str] = []
                for o in others:
                    excl_secs.extend(
                        [
                            f"{o}专业",
                            f"仅{o}专业",
                            f"{o}专业核心课",
                            f"{o}专业矩阵图",
                            f"{o}专业支撑关系矩阵图",
                        ]
                    )
                    excl_rows.append(f"{o}卓越计划")
                specs.append(
                    {
                        "path": path,
                        "doc_code": doc_code,
                        "title": f"{major}专业培养方案（{grade}版）",
                        "major": major,
                        "grade": grade,
                        "effective_from_ym": eff_ym,
                        "is_answerable": 1,
                        "page_range": [p_start, p_end],
                        "cmap_repair": has_fbm,
                        "exclude_sections": excl_secs,
                        "exclude_row_markers": excl_rows,
                    }
                )

    return specs


def ensure_rule_profile_yaml(spec: dict[str, Any], rules_dir: Path | None = None) -> Path:
    """若 `doc_code` 尚无对应 YAML 规则覆盖文件则自动创建（幂等，不覆盖人工微调配置）。"""
    rdir = rules_dir or get_settings().parse_rules_path
    rdir.mkdir(parents=True, exist_ok=True)
    target = rdir / f"{spec['doc_code']}.yaml"
    if target.exists():
        return target
    payload: dict[str, Any] = {
        "page_range": spec.get("page_range"),
        "cmap_repair": bool(spec.get("cmap_repair", False)),
    }
    if spec.get("exclude_sections"):
        payload["exclude_sections"] = spec["exclude_sections"]
    if spec.get("exclude_row_markers"):
        payload["exclude_row_markers"] = spec["exclude_row_markers"]
    target.write_text(
        yaml.safe_dump(payload, allow_unicode=True, sort_keys=False),
        encoding="utf-8",
    )
    return target


def discover_plans_in_docs(
    docs_dir: Path, *, write_missing_rules: bool = True
) -> list[dict[str, Any]]:
    """扫描 `docs/` 下所有培养方案 PDF 并拆分去重，可选自动补全缺失的 YAML 规则文件。"""
    all_specs: list[dict[str, Any]] = []
    seen_codes: set[str] = set()
    for pdf_path in sorted(docs_dir.glob("*培养方案*.pdf")):
        for spec in split_college_pdf(pdf_path):
            if spec["doc_code"] in seen_codes:
                continue
            seen_codes.add(spec["doc_code"])
            if write_missing_rules:
                ensure_rule_profile_yaml(spec)
            all_specs.append(spec)
    return all_specs
