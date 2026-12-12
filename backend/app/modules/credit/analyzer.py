"""成绩分析：上传成绩文件 → 课程归一 → 学分归集 → 模块汇总。

方案 §4.11 / §6.4（简化版）：
- 课程归一：课程号精确 > 标准名 > 别名（去括号）> 模糊；
- 学分归集：按培养方案课程表归到模块，汇总已修学分；
- 差值：模块要求学分（基线）未建档时，gap 输出 null（R2 降级）。
"""
from __future__ import annotations

import csv
import io
import json
import re
from dataclasses import dataclass, field

from app.db.models import Chunk
from app.modules.query.understanding import canonicalize


# 成绩单表格列关键词（用于定位列）
TRANSCRIPT_COLS = {
    "name": ["课程名称", "课程名", "课程", "科目"],
    "code": ["课程编号", "课程号", "编号", "课程编码"],
    "credit": ["学分", "学分数"],
    "score": ["成绩", "分数", "总评", "绩点", "等级"],
}


def _clean_cell(c) -> str:
    """清理单元格：控制字符、换行、空白。"""
    if c is None:
        return ""
    return re.sub(r"[\x00-\x08\x0b\x0c\x0e-\x1f]", "", str(c)).replace("\n", "").replace("\r", "").strip()


@dataclass
class TranscriptRow:
    name: str = ""
    code: str = ""
    credit: float | None = None
    score: str = ""
    raw: dict = field(default_factory=dict)


@dataclass
class MatchedCourse:
    name: str
    code: str
    credit: float | None
    module: str
    grade: int
    method: str
    score: float = 0.0


class CreditAnalyzer:
    def __init__(self, db_session) -> None:
        self.s = db_session
        self.courses: dict[str, dict] = {}  # course_code -> info
        self.by_name: dict[str, dict] = {}  # canonical name -> info
        self._load_courses()

    def _load_courses(self) -> None:
        rows = self.s.query(Chunk).filter(Chunk.chunk_type == "table_row", Chunk.course_code.isnot(None)).all()
        for r in rows:
            try:
                f = json.loads(r.structured_json or "{}")
            except Exception:
                continue
            name = f.get("course_name") or ""
            code = f.get("course_code") or ""
            if not name:
                continue
            info = {
                "name": name, "code": code, "credit": f.get("credit"),
                "module": r.module_code or "", "grade": r.grade,
            }
            if code and code not in self.courses:
                self.courses[code] = info
            key = canonicalize(name)
            if key and key not in self.by_name:
                self.by_name[key] = info

    def parse_transcript(self, content: bytes, filename: str) -> list[TranscriptRow]:
        """解析成绩文件：CSV / Excel / PDF / Word。"""
        name = (filename or "").lower()
        if name.endswith((".xlsx", ".xls")):
            return self._parse_xlsx(content)
        if name.endswith(".pdf"):
            return self._parse_pdf_transcript(content)
        if name.endswith((".docx", ".doc")):
            return self._parse_docx_transcript(content)
        return self._parse_csv(content)

    def _parse_pdf_transcript(self, content: bytes) -> list[TranscriptRow]:
        import pdfplumber

        rows: list[TranscriptRow] = []
        with pdfplumber.open(io.BytesIO(content)) as pdf:
            for page in pdf.pages:
                for tbl in page.extract_tables():
                    rows.extend(self._rows_from_table(tbl))
                # 兜底：部分成绩单非表格，用文本行解析
                if not rows:
                    rows.extend(self._rows_from_text(page.extract_text() or ""))
        return rows

    def _parse_docx_transcript(self, content: bytes) -> list[TranscriptRow]:
        import docx

        doc = docx.Document(io.BytesIO(content))
        rows: list[TranscriptRow] = []
        for tbl in doc.tables:
            raw = [[c.text.strip() for c in r.cells] for r in tbl.rows]
            rows.extend(self._rows_from_table(raw))
        return rows

    def _rows_from_table(self, raw_table) -> list[TranscriptRow]:
        table = [[_clean_cell(c) for c in row] for row in raw_table]
        table = [r for r in table if any(r)]
        if not table:
            return []
        header_idx = self._find_header_row(table)
        if header_idx is None:
            return []
        headers = table[header_idx]
        col_idx = self._locate_transcript_cols(headers)
        if "name" not in col_idx:
            return []
        rows = []
        for row in table[header_idx + 1 :]:
            r = self._row_from_cells(headers, row, col_idx)
            if r.name or r.code:
                rows.append(r)
        return rows

    @staticmethod
    def _find_header_row(table: list[list[str]]) -> int | None:
        """定位表头行：含「课程名称/课程/学分」关键词。"""
        for i, row in enumerate(table):
            joined = "".join(row)
            if ("课程" in joined or "科目" in joined) and ("学分" in joined or "成绩" in joined or "分数" in joined):
                return i
        # 退而求其次：含「课程名」或「学分」单独
        for i, row in enumerate(table):
            joined = "".join(row)
            if "学分" in joined or "成绩" in joined or "分数" in joined:
                return i
        return None

    @staticmethod
    def _locate_transcript_cols(headers: list[str]) -> dict[str, int]:
        idx: dict[str, int] = {}
        for i, h in enumerate(headers):
            for key, hints in TRANSCRIPT_COLS.items():
                if key in idx:
                    continue
                if any(k in h for k in hints):
                    idx[key] = i
                    break
        return idx

    @staticmethod
    def _row_from_cells(headers: list[str], cells: list[str], col_idx: dict) -> TranscriptRow:
        def get(key):
            i = col_idx.get(key)
            return (cells[i].strip() if (i is not None and i < len(cells)) else "")

        name = get("name")
        code = get("code")
        credit_s = get("credit")
        score = get("score")

        def to_float(s):
            m = re.search(r"-?\d+(?:\.\d+)?", s or "")
            return float(m.group()) if m else None

        # 学分列可能混在名称后括号里（如"数据结构（4学分）"），兜底提取
        if credit_s == "" and name:
            m = re.search(r"(\d+(?:\.\d+)?)\s*学分", name)
            if m:
                credit_s = m.group(1)
        return TranscriptRow(name=name, code=code, credit=to_float(credit_s), score=score,
                             raw=dict(zip(headers, cells)))

    @staticmethod
    def _rows_from_text(text: str) -> list[TranscriptRow]:
        """兜底：从纯文本按「课程名 + 数字」模式抽取（容错）。"""
        rows: list[TranscriptRow] = []
        for line in (text or "").splitlines():
            line = _clean_cell(line).strip()
            if not line or len(line) > 40:
                continue
            # 形如「课程名 3 85」或「课程名 3.0 85 优秀」
            m = re.match(r"^([\u4e00-\u9fffA-Za-z（）()·\- ]{2,20}?)\s+(\d+(?:\.\d+)?)\s*(\S*)$", line)
            if m:
                name, credit, score = m.group(1).strip(), m.group(2), m.group(3)
                rows.append(TranscriptRow(name=name, credit=float(credit) if credit else None, score=score))
        return rows

    def _parse_csv(self, content: bytes) -> list[TranscriptRow]:
        # 尝试 UTF-8，失败则 GBK
        text = None
        for enc in ("utf-8-sig", "utf-8", "gbk"):
            try:
                text = content.decode(enc)
                break
            except UnicodeDecodeError:
                continue
        if text is None:
            return []
        reader = csv.DictReader(io.StringIO(text))
        rows = []
        for raw in reader:
            r = self._row_from_dict(raw)
            if r.name or r.code:
                rows.append(r)
        return rows

    def _parse_xlsx(self, content: bytes) -> list[TranscriptRow]:
        import openpyxl

        wb = openpyxl.load_workbook(io.BytesIO(content), read_only=True, data_only=True)
        ws = wb.active
        it = ws.iter_rows(values_only=True)
        header = next(it, None)
        if not header:
            return []
        rows = []
        for vals in it:
            raw = {str(header[i]): (vals[i] if i < len(vals) else None) for i in range(len(header))}
            r = self._row_from_dict(raw)
            if r.name or r.code:
                rows.append(r)
        return rows

    @staticmethod
    def _row_from_dict(raw: dict) -> TranscriptRow:
        def pick(keys):
            for k in keys:
                if k in raw and raw[k] not in (None, ""):
                    return str(raw[k]).strip()
            return ""

        name = pick(["课程名称", "课程名", "课程", "名称", "科目"])
        code = pick(["课程编号", "课程号", "编号", "课程编码"])
        credit = pick(["学分", "学分数"])
        score = pick(["成绩", "分数", "总评", "绩点"])

        def to_float(s):
            m = re.search(r"-?\d+(?:\.\d+)?", s or "")
            return float(m.group()) if m else None

        return TranscriptRow(name=name, code=code, credit=to_float(credit), score=score, raw=raw)

    def match(self, row: TranscriptRow, grade: int | None = None) -> MatchedCourse | None:
        """课程归一：号 > 名 > 别名 > 模糊。"""
        # L1 课程号
        if row.code:
            info = self.courses.get(row.code)
            if info and (grade is None or info["grade"] == grade):
                return MatchedCourse(info["name"], info["code"], info["credit"], info["module"], info["grade"], "code", 1.0)
        if not row.name:
            return None
        key = canonicalize(row.name)
        # L2 标准名
        if key in self.by_name:
            info = self.by_name[key]
            if grade is None or info["grade"] == grade:
                return MatchedCourse(info["name"], info["code"], info["credit"], info["module"], info["grade"], "std_name", 1.0)
        # L3 别名（去括号）
        for k, info in self.by_name.items():
            if grade and info["grade"] != grade:
                continue
            if key and (key == k or k in key or key in k):
                return MatchedCourse(info["name"], info["code"], info["credit"], info["module"], info["grade"], "alias", 0.95)
        # L4 模糊
        best = self._fuzzy(key, grade)
        if best:
            info = best
            return MatchedCourse(info["name"], info["code"], info["credit"], info["module"], info["grade"], "fuzzy", 0.9)
        return None

    def _fuzzy(self, key: str, grade: int | None) -> dict | None:
        from rapidfuzz import fuzz

        best, best_score = None, 0.0
        for k, info in self.by_name.items():
            if grade and info["grade"] != grade:
                continue
            sc = fuzz.ratio(key, k) / 100.0
            if sc > best_score:
                best, best_score = info, sc
        return best if best_score >= 0.86 else None

    def analyze(self, content: bytes, filename: str, grade: int | None = None) -> dict:
        """执行分析，返回结构化结果。"""
        rows = self.parse_transcript(content, filename)
        matched: list[dict] = []
        unmatched: list[dict] = []
        module_sum: dict[str, float] = {}
        total_credit = 0.0

        for row in rows:
            m = self.match(row, grade)
            if m:
                credit = m.credit if m.credit is not None else row.credit
                credit = credit or 0.0
                total_credit += credit
                module_sum[m.module or "（未分模块）"] = module_sum.get(m.module or "（未分模块）", 0.0) + credit
                matched.append({
                    "input_name": row.name, "input_code": row.code,
                    "course_name": m.name, "course_code": m.code, "credit": credit,
                    "module": m.module, "grade": m.grade, "method": m.method,
                })
            else:
                unmatched.append({"name": row.name, "code": row.code, "credit": row.credit})

        return {
            "total_rows": len(rows),
            "matched_count": len(matched),
            "unmatched_count": len(unmatched),
            "total_credit": round(total_credit, 2),
            "modules": [
                {"module": k, "earned": round(v, 2), "required": None, "gap": None}
                for k, v in sorted(module_sum.items(), key=lambda x: -x[1])
            ],
            "matched": matched,
            "unmatched": unmatched,
        }
