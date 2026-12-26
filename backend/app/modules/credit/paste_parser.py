"""教务网页复制粘贴成绩单解析器：HTML `<table>` 优先 + 纯文本/TSV 锚点状态机兜底。

输入：剪贴板 HTML 字符串、纯文本及可选的已有成绩行（用于分页粘贴增量合并去重）。
输出：`ParsePasteResponse`（合并去重后的行、新增/跳过计数、被拦截的残缺行与警告）。
上下游：由学分粘贴解析路由调用，输出经用户确认后交由 `CreditAggregator.import_transcript` 入库。
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from html.parser import HTMLParser
from typing import Any

from app.schemas.credit import (
    IncompleteRowWarning,
    ParsePasteResponse,
    PasteTranscriptRow,
)

_SEMESTER_RE = re.compile(r"^20\d{2}-20\d{2}[春夏秋冬]季学期$")
_RETAKE_SEM_RE = re.compile(r"^20\d{2}-20\d{2}(?:-\d+|[春夏秋冬]季学期)$")
_COURSE_CODE_RE = re.compile(r"^[A-Za-z0-9]{4,16}$")
_NUM_RE = re.compile(r"^\d+(?:\.\d+)?$")
_SCORE_RE = re.compile(
    r"^(?:\d+(?:\.\d+)?|[A-NP-Za-np-z][+-]?|优|良|中|及格|不及格|通过|未通过|不通过|免修|合格|不合格|缓考|缺考)$"
)
_NON_NUMERIC_SCORE_RE = re.compile(
    r"^(?:[A-Za-z][+-]?|优|良|中|及格|不及格|通过|未通过|不通过|免修|合格|不合格|缓考|缺考)$"
)
_ATTR_SET = {"必修", "选修", "限选", "任选", "必选", "公选", "通选"}
_EXAM_METHOD_SET = {"考试", "考查", "其它", "其他"}
_EXAM_NATURE_RE = re.compile(r"^(?:正常考试|缓考|免修|旷考|(?:补考|重修)[一二三四五六123456]?)$")
_HEADER_TOKENS = {
    "序号",
    "开课学期",
    "课程编号",
    "课程编码",
    "课程名称",
    "开课单位",
    "成绩",
    "成绩标识",
    "学分",
    "总学时",
    "绩点",
    "补重学期",
    "考核方式",
    "考试性质",
    "课程属性",
    "课程性质",
    "通选课类别",
}
_DEPT_HINTS = ("学院", "部", "中心", "处", "室", "系", "馆")


class _TableHTMLParser(HTMLParser):
    """基于标准库 `HTMLParser` 提取网页剪贴板中的 `<table><tr><th>/<td>` 二维文本矩阵。"""

    def __init__(self) -> None:
        super().__init__()
        self.tables: list[list[list[str]]] = []
        self._in_table = False
        self._in_row = False
        self._in_cell = False
        self._cur_table: list[list[str]] = []
        self._cur_row: list[str] = []
        self._cur_cell: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        t = tag.lower()
        if t == "table":
            self._in_table = True
            self._cur_table = []
        elif t == "tr" and self._in_table:
            self._in_row = True
            self._cur_row = []
        elif t in ("td", "th") and self._in_row:
            self._in_cell = True
            self._cur_cell = []

    def handle_endtag(self, tag: str) -> None:
        t = tag.lower()
        if t in ("td", "th") and self._in_cell:
            self._in_cell = False
            txt = " ".join("".join(self._cur_cell).split())
            self._cur_row.append(txt)
        elif t == "tr" and self._in_row:
            self._in_row = False
            if any(c != "" for c in self._cur_row):
                self._cur_table.append(self._cur_row)
        elif t == "table" and self._in_table:
            self._in_table = False
            if self._cur_table:
                self.tables.append(self._cur_table)

    def handle_data(self, data: str) -> None:
        if self._in_cell:
            self._cur_cell.append(data)


def _to_float(val: str | None) -> float | None:
    if not val:
        return None
    s = val.strip()
    if _NUM_RE.match(s):
        return float(s)
    return None


def _row_dedup_key(r: PasteTranscriptRow) -> tuple[str, str, str]:
    """生成分页粘贴增量去重键：`(课程编码或课程名, 学期, 考试性质)`。"""
    code = (r.course_code or r.course_name).strip().upper()
    sem = (r.semester or "").strip()
    nat = (r.exam_nature or "正常考试").strip()
    return (code, sem, nat)


def _parse_html_tables(
    html: str,
) -> tuple[list[PasteTranscriptRow], list[IncompleteRowWarning]]:
    """解析 HTML 中行数最多的 `<table>`，拦截缺少学分或属性/性质均为空的残缺行。"""
    parser = _TableHTMLParser()
    parser.feed(html)
    if not parser.tables:
        return ([], [])

    # 选择行数最多的主表格，跳过导航/布局用小表格
    table = max(parser.tables, key=len)
    if len(table) < 2:
        return ([], [])

    header_row = table[0]
    col_map: dict[str, int] = {}
    for idx, h in enumerate(header_row):
        hs = re.sub(r"\s+", "", h)
        if "序号" in hs:
            col_map["seq"] = idx
        elif "开课学期" in hs or hs == "学期":
            col_map["semester"] = idx
        elif "课程编号" in hs or "课程编码" in hs or "课程代码" in hs:
            col_map["course_code"] = idx
        elif "课程名称" in hs or hs == "课程名":
            col_map["course_name"] = idx
        elif "开课单位" in hs or "开课学院" in hs:
            col_map["department"] = idx
        elif hs == "学分":
            col_map["credit"] = idx
        elif "总学时" in hs or hs == "学时":
            col_map["hours"] = idx
        elif hs == "成绩" or "总评成绩" in hs:
            col_map["score_raw"] = idx
        elif "绩点" in hs:
            col_map["grade_point"] = idx
        elif "补重学期" in hs:
            col_map["retake_semester"] = idx
        elif "考核方式" in hs:
            col_map["exam_method"] = idx
        elif "考试性质" in hs:
            col_map["exam_nature"] = idx
        elif "课程属性" in hs:
            col_map["course_attr"] = idx
        elif "课程性质" in hs:
            col_map["course_nature"] = idx
        elif "通选课" in hs:
            col_map["gen_ed_category"] = idx
        elif "成绩标识" in hs:
            col_map["score_flag"] = idx

    if "course_name" not in col_map or "credit" not in col_map:
        return ([], [])

    rows_out: list[PasteTranscriptRow] = []
    incomplete: list[IncompleteRowWarning] = []

    def get_col(row: list[str], key: str) -> str | None:
        idx = col_map.get(key)
        if idx is None or idx >= len(row):
            return None
        v = row[idx].strip()
        return v if v else None

    for raw_r in table[1:]:
        cname = get_col(raw_r, "course_name")
        if not cname:
            continue
        seq_s = get_col(raw_r, "seq")
        seq = int(seq_s) if seq_s and seq_s.isdigit() else None
        ccode = get_col(raw_r, "course_code")
        cred = _to_float(get_col(raw_r, "credit"))
        cattr = get_col(raw_r, "course_attr")
        cnat = get_col(raw_r, "course_nature")

        if cred is None or (not cattr and not cnat):
            incomplete.append(
                IncompleteRowWarning(
                    seq=seq,
                    course_code=ccode,
                    course_name=cname,
                    reason="残缺行：缺少学分或课程属性/课程性质",
                )
            )
            continue

        score_raw = get_col(raw_r, "score_raw")
        score_num = _to_float(score_raw)
        rows_out.append(
            PasteTranscriptRow(
                seq=seq,
                semester=get_col(raw_r, "semester"),
                course_code=ccode,
                course_name=cname,
                department=get_col(raw_r, "department"),
                credit=cred,
                hours=_to_float(get_col(raw_r, "hours")),
                score_raw=score_raw,
                score_num=score_num,
                grade_point=_to_float(get_col(raw_r, "grade_point")),
                score_flag=get_col(raw_r, "score_flag"),
                retake_semester=get_col(raw_r, "retake_semester"),
                exam_method=get_col(raw_r, "exam_method"),
                exam_nature=get_col(raw_r, "exam_nature"),
                course_attr=cattr,
                course_nature=cnat,
                gen_ed_category=get_col(raw_r, "gen_ed_category"),
            )
        )
    return (rows_out, incomplete)


def _strip_repeated_headers(lines: list[str]) -> list[str]:
    """剥离分页复制产生的重复表头段（连续 4 行及以上命中已知表头列名）。"""
    out: list[str] = []
    i = 0
    while i < len(lines):
        if lines[i] in _HEADER_TOKENS:
            j = i
            while j < len(lines) and lines[j] in _HEADER_TOKENS:
                j += 1
            if (j - i) >= 4:
                i = j
                continue
        out.append(lines[i])
        i += 1
    return out


def _parse_text_state_machine(
    text: str,
) -> tuple[list[PasteTranscriptRow], list[IncompleteRowWarning]]:
    """基于锚点的纯文本状态机，同时兼容 TSV 制表符行与逐行单元格粘贴文本。"""
    raw_lines = [ln.strip() for ln in text.splitlines() if ln.strip()]
    if not raw_lines:
        return ([], [])

    # 优先识别 TSV 剪贴板格式：包装为 <table> 后直接复用 HTML 表格解析器
    tsv_lines = [ln for ln in raw_lines if "\t" in ln]
    if len(tsv_lines) >= 2 and any("课程" in ln for ln in tsv_lines[:2]):
        html_rows = "<tr>" + "</tr><tr>".join(
            "".join(f"<td>{c}</td>" for c in ln.split("\t")) for ln in tsv_lines
        ) + "</tr>"
        return _parse_html_tables(f"<table>{html_rows}</table>")

    lines = _strip_repeated_headers(raw_lines)

    # 逐行单元格锚点状态机：以连续三行 `(序号≤500, 开课学期, 课程编码)` 作为新课程块起点
    blocks: list[list[str]] = []
    i = 0
    while i < len(lines):
        if (
            i + 2 < len(lines)
            and lines[i].isdigit()
            and int(lines[i]) <= 500
            and _SEMESTER_RE.match(lines[i + 1])
            and _COURSE_CODE_RE.match(lines[i + 2])
        ):
            blocks.append([lines[i], lines[i + 1], lines[i + 2]])
            i += 3
        elif blocks:
            blocks[-1].append(lines[i])
            i += 1
        else:
            i += 1

    parsed: list[PasteTranscriptRow] = []
    incomplete: list[IncompleteRowWarning] = []

    for blk in blocks:
        seq = int(blk[0])
        semester = blk[1]
        course_code = blk[2]
        rest = blk[3:]
        if not rest:
            incomplete.append(
                IncompleteRowWarning(
                    seq=seq, course_code=course_code, reason="末尾截断：缺少课程名称与学分"
                )
            )
            continue

        course_name = rest[0]
        tail = rest[1:]
        credit: float | None = None
        hours: float | None = None
        grade_point: float | None = None
        score_raw: str | None = None
        score_num: float | None = None
        department: str | None = None
        retake_sem: str | None = None
        exam_method: str | None = None
        exam_nature: str | None = None
        course_attr: str | None = None
        course_nature: str | None = None
        gen_ed: str | None = None

        consumed: set[int] = set()
        if (
            tail
            and any(k in tail[0] for k in _DEPT_HINTS)
            and "课程" not in tail[0]
            and "/" not in tail[0]
        ):
            department = tail[0]
            consumed.add(0)

        # 按词典与正则认领尾部分类字段（课程属性/考核方式/考试性质/补重学期/课程性质）
        nature_idx: int | None = None
        for idx, tok in enumerate(tail):
            if idx in consumed:
                continue
            if tok in _ATTR_SET and course_attr is None:
                course_attr = tok
                consumed.add(idx)
            elif tok in _EXAM_METHOD_SET and exam_method is None:
                exam_method = tok
                consumed.add(idx)
            elif _EXAM_NATURE_RE.match(tok) and exam_nature is None:
                exam_nature = tok
                consumed.add(idx)
            elif _RETAKE_SEM_RE.match(tok) and retake_sem is None:
                retake_sem = tok
                consumed.add(idx)
            elif (
                "课程" in tok
                or "/" in tok
                or "思政" in tok
                or "通识" in tok
                or "平台" in tok
                or "核心" in tok
                or "选修" in tok
            ) and course_nature is None:
                course_nature = tok
                nature_idx = idx
                consumed.add(idx)

        # 收集剩余数值 token，以及可选的非数值等级成绩（须位于课程性质之前）与通选课类别
        nums_rem: list[str] = []
        for idx, tok in enumerate(tail):
            if idx in consumed:
                continue
            if _NUM_RE.match(tok):
                nums_rem.append(tok)
            elif (
                score_raw is None
                and _NON_NUMERIC_SCORE_RE.match(tok)
                and (nature_idx is None or idx < nature_idx)
            ):
                score_raw = tok
            elif course_nature is not None and gen_ed is None and not _NON_NUMERIC_SCORE_RE.match(tok):
                gen_ed = tok

        if score_raw is not None:
            # 非数值成绩（如 P/C/优）已认领，剩余数字按 [学分, 学时, 绩点] 顺序分配
            if len(nums_rem) >= 1:
                credit = float(nums_rem[0])
            if len(nums_rem) >= 2:
                hours = float(nums_rem[1])
            if len(nums_rem) >= 3:
                grade_point = float(nums_rem[2])
        else:
            if len(nums_rem) >= 4:
                v0, v1, v2, v3 = (
                    float(nums_rem[0]),
                    float(nums_rem[1]),
                    float(nums_rem[2]),
                    float(nums_rem[3]),
                )
                # 通过量级启发式区分教务列序：[学分≤12, 学时>12, 成绩, 绩点] vs [成绩, 学分, 学时, 绩点]
                if v1 > 12.0 and v0 <= 12.0:
                    credit, hours = v0, v1
                    score_raw, score_num = nums_rem[2], v2
                    grade_point = v3
                else:
                    score_raw, score_num = nums_rem[0], v0
                    credit, hours, grade_point = v1, v2, v3
            elif len(nums_rem) == 3:
                v0, v1, v2 = float(nums_rem[0]), float(nums_rem[1]), float(nums_rem[2])
                if not course_attr and not course_nature:
                    # 跨页截断行缺课程属性与性质，仅暂填学分并在下方统一拦截入 incomplete
                    credit = float(nums_rem[1])
                elif v0 > 12.0 and v1 <= 12.0:
                    score_raw, score_num = nums_rem[0], v0
                    credit, hours = v1, v2
                else:
                    credit, hours, grade_point = v0, v1, v2
            elif len(nums_rem) == 2:
                v0, v1 = float(nums_rem[0]), float(nums_rem[1])
                if v0 > 12.0 and v1 <= 12.0:
                    score_raw, score_num = nums_rem[0], v0
                    credit = v1
                else:
                    credit, hours = v0, v1
            elif len(nums_rem) == 1:
                credit = float(nums_rem[0])

        if credit is None or (not course_attr and not course_nature):
            incomplete.append(
                IncompleteRowWarning(
                    seq=seq,
                    course_code=course_code,
                    course_name=course_name,
                    reason="末尾截断：缺少学分或课程属性/课程性质",
                )
            )
            continue

        parsed.append(
            PasteTranscriptRow(
                seq=seq,
                semester=semester,
                course_code=course_code,
                course_name=course_name,
                department=department,
                credit=credit,
                hours=hours,
                score_raw=score_raw,
                score_num=score_num,
                grade_point=grade_point,
                retake_semester=retake_sem,
                exam_method=exam_method,
                exam_nature=exam_nature,
                course_attr=course_attr,
                course_nature=course_nature,
                gen_ed_category=gen_ed,
            )
        )

    return (parsed, incomplete)


def parse_paste_transcript(
    *,
    html: str | None = None,
    text: str = "",
    existing_rows: list[PasteTranscriptRow] | None = None,
) -> ParsePasteResponse:
    """解析剪贴板成绩单（HTML `<table>` 优先，纯文本状态机兜底），并与已有行增量去重合并。"""
    rows: list[PasteTranscriptRow] = []
    incomplete: list[IncompleteRowWarning] = []

    if html and "<table" in html.lower():
        rows, incomplete = _parse_html_tables(html)
    if not rows and text:
        rows, incomplete = _parse_text_state_machine(text)

    existing = list(existing_rows or [])
    seen_keys = {_row_dedup_key(r) for r in existing}
    added_count = 0
    dedup_skipped = 0
    merged_rows = list(existing)

    for r in rows:
        k = _row_dedup_key(r)
        if k in seen_keys:
            dedup_skipped += 1
            continue
        seen_keys.add(k)
        merged_rows.append(r)
        added_count += 1

    warnings: list[str] = []
    if incomplete:
        warnings.append(
            f"检测到 {len(incomplete)} 条残缺/截断行，已拦截未计入，请补复制对应页"
        )
    if not rows and not incomplete:
        warnings.append("未能从粘贴内容中识别出有效成绩行，请确认已复制完整教务成绩表格")

    return ParsePasteResponse(
        parsed_rows=merged_rows,
        added_count=added_count,
        dedup_skipped=dedup_skipped,
        incomplete_rows=incomplete,
        warnings=warnings,
    )
