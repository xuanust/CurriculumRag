"""Web copy-paste transcript parser (HTML <table> priority + plain-text state machine)."""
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
_COURSE_CODE_RE = re.compile(r"^[A-Za-z0-9]{4,16}$")
_NUM_RE = re.compile(r"^\d+(?:\.\d+)?$")
_SCORE_RE = re.compile(r"^(?:\d+(?:\.\d+)?|[A-Za-z][+-]?|优|良|中|及格|不及格|通过|未通过|不通过|免修|合格|不合格)$")
_ATTR_SET = {"必修", "选修", "限选", "任选", "必选"}
_EXAM_METHOD_SET = {"考试", "考查", "其它", "其他"}
_EXAM_NATURE_SET = {"正常考试", "补考", "重修一", "重修二", "重修三", "缓考"}


class _TableHTMLParser(HTMLParser):
    """Stdlib HTML parser extracting <table><tr><th>/<td> cells cleanly."""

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
    code = (r.course_code or r.course_name).strip().upper()
    sem = (r.semester or "").strip()
    nat = (r.exam_nature or "正常考试").strip()
    return (code, sem, nat)


def _parse_html_tables(
    html: str,
) -> tuple[list[PasteTranscriptRow], list[IncompleteRowWarning]]:
    parser = _TableHTMLParser()
    parser.feed(html)
    if not parser.tables:
        return ([], [])

    # Pick largest table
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


def _parse_text_state_machine(
    text: str,
) -> tuple[list[PasteTranscriptRow], list[IncompleteRowWarning]]:
    """Anchor-based plain-text state machine supporting line-per-cell & TSV clipboard text."""
    lines = [ln.strip() for ln in text.splitlines() if ln.strip()]
    if not lines:
        return ([], [])

    # Check TSV mode first (tab-separated rows from clipboard)
    tsv_lines = [ln for ln in lines if "\t" in ln]
    if len(tsv_lines) >= 2 and any("课程" in ln for ln in tsv_lines[:2]):
        html_rows = "<tr>" + "</tr><tr>".join(
            "".join(f"<td>{c}</td>" for c in ln.split("\t")) for ln in tsv_lines
        ) + "</tr>"
        return _parse_html_tables(f"<table>{html_rows}</table>")

    # Line-per-cell anchor state machine: anchor is (seq_digits, semester, course_code)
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
        # Find score_raw or numeric sequence [credit, hours, grade_point]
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

        # Locate cluster of numeric fields (credit, hours, grade_point)
        num_indices = [idx for idx, t in enumerate(tail) if _NUM_RE.match(t)]
        # Typical order after course_name: [department?], score_raw, credit, hours, grade_point, ...
        # Or [department?], credit, hours, score_raw, grade_point
        consumed: set[int] = set()
        if tail and ("学院" in tail[0] or "部" in tail[0] or "中心" in tail[0]):
            department = tail[0]
            consumed.add(0)

        # Claim tail categorical fields by dictionary/regex
        for idx, tok in enumerate(tail):
            if idx in consumed:
                continue
            if tok in _ATTR_SET and course_attr is None:
                course_attr = tok
                consumed.add(idx)
            elif tok in _EXAM_METHOD_SET and exam_method is None:
                exam_method = tok
                consumed.add(idx)
            elif tok in _EXAM_NATURE_SET and exam_nature is None:
                exam_nature = tok
                consumed.add(idx)
            elif _SEMESTER_RE.match(tok) and retake_sem is None:
                retake_sem = tok
                consumed.add(idx)
            elif ("课程" in tok or "/" in tok or "思政" in tok or "通识" in tok or "平台" in tok or "核心" in tok) and course_nature is None:
                course_nature = tok
                consumed.add(idx)

        remaining = [tok for idx, tok in enumerate(tail) if idx not in consumed]
        # Parse numbers/grade from remaining tokens
        # Common layouts:
        #   [score_raw, credit, hours, grade_point]  (e.g. ["87", "3.0", "48", "3.7"] or ["P", "1.0", "16", "0"])
        #   [credit, hours, score_raw, grade_point]
        nums_rem = [t for t in remaining if _NUM_RE.match(t)]
        non_nums_rem = [t for t in remaining if not _NUM_RE.match(t)]

        if non_nums_rem:
            # Letter/Chinese score like "P", "优"
            for t in non_nums_rem:
                if _SCORE_RE.match(t) and score_raw is None:
                    score_raw = t
                elif course_nature is not None and gen_ed is None:
                    gen_ed = t
            if len(nums_rem) >= 1:
                credit = float(nums_rem[0])
            if len(nums_rem) >= 2:
                hours = float(nums_rem[1])
            if len(nums_rem) >= 3:
                grade_point = float(nums_rem[2])
        else:
            if len(nums_rem) >= 4:
                # Distinguish [score, credit, hours, gp] vs [credit, hours, gp, ...]
                v0, v1, v2, v3 = float(nums_rem[0]), float(nums_rem[1]), float(nums_rem[2]), float(nums_rem[3])
                if v1 <= 15.0 and v0 >= 15.0:
                    score_raw, score_num = nums_rem[0], v0
                    credit, hours, grade_point = v1, v2, v3
                elif v0 <= 15.0 and v1 >= 8.0 and v2 <= 100.0:
                    credit, hours = v0, v1
                    if v2 > 5.0:
                        score_raw, score_num = nums_rem[2], v2
                        grade_point = v3
                    else:
                        score_raw, score_num = nums_rem[3], v3
                        grade_point = v2
                else:
                    score_raw, score_num = nums_rem[0], v0
                    credit, hours, grade_point = v1, v2, v3
            elif len(nums_rem) == 3:
                v0, v1, v2 = float(nums_rem[0]), float(nums_rem[1]), float(nums_rem[2])
                if v0 <= 15.0:
                    credit, hours, grade_point = v0, v1, v2
                else:
                    score_raw, score_num = nums_rem[0], v0
                    credit, hours = v1, v2
            elif len(nums_rem) == 2:
                credit, hours = float(nums_rem[0]), float(nums_rem[1])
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
    """Parse pasted transcript (HTML <table> priority + text state machine fallback) & dedup."""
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
