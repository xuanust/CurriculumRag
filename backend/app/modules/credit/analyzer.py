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
# 注意：code 必须在 name 之前，否则「课程号/课程编号」这类表头会被 name 的
# 「课程」子串抢先命中，导致课程编号丢失、被误当作课程名。
TRANSCRIPT_COLS = {
    "code": ["课程编号", "课程号", "课程代码", "课程编码", "编号"],
    "name": ["课程名称", "课程名", "课程", "科目"],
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
        rows: list[TranscriptRow] = []
        # 支持左右双栏成绩单（表头对称重复）
        for sub_headers, start, end in self._split_headers(headers):
            col_idx = self._locate_transcript_cols(sub_headers)
            if "name" not in col_idx:
                continue
            for row in table[header_idx + 1 :]:
                cells = row[start:end]
                r = self._row_from_cells(sub_headers, cells, col_idx)
                if r.name or r.code:
                    rows.append(r)
        return rows

    @staticmethod
    def _split_headers(headers: list[str]) -> list[tuple[list[str], int, int]]:
        """检测左右双栏表头（前一半与后一半对称），拆分为多栏。"""
        n = len(headers)
        if n >= 8 and n % 2 == 0:
            half = n // 2
            left = [h for h in headers[:half] if h]
            right = [h for h in headers[half:] if h]
            if left and left == right:
                return [(headers[:half], 0, half), (headers[half:], half, n)]
        return [(headers, 0, n)]

    @staticmethod
    def _find_header_row(table: list[list[str]]) -> int | None:
        """定位表头行：含「课程名称/课程/学分」关键词（忽略空格）。"""
        for i, row in enumerate(table):
            joined = "".join(row).replace(" ", "")
            if ("课程" in joined or "科目" in joined) and ("学分" in joined or "成绩" in joined or "分数" in joined):
                return i
        for i, row in enumerate(table):
            joined = "".join(row).replace(" ", "")
            if "学分" in joined or "成绩" in joined or "分数" in joined:
                return i
        return None

    @staticmethod
    def _locate_transcript_cols(headers: list[str]) -> dict[str, int]:
        idx: dict[str, int] = {}
        for i, raw_h in enumerate(headers):
            h = (raw_h or "").replace(" ", "")
            for key, hints in TRANSCRIPT_COLS.items():
                if key in idx:
                    continue
                if any(k in h for k in hints):
                    idx[key] = i
                    break
        return idx

    @staticmethod
    def _clean_course_name(name: str) -> str:
        """清洗成绩单课程名中混入的「学期」污染。

        现象：PDF 渲染时「学期」二字与课程名重叠，形成「大学学期生」「线学性期代数」、
        「J学av期a」「习学近平期新时代」等。
        规律：『学』插在第 2 个字符位，『期』落在其后（位置 2—5）—— 成对混入时才清洗。
        """
        if not name or len(name) < 4:
            return name
        if name[1] == "学":
            qi = name.find("期", 2, 6)
            if qi != -1:
                name = name[:1] + name[2:qi] + name[qi + 1 :]
        return name

    @staticmethod
    def _row_from_cells(headers: list[str], cells: list[str], col_idx: dict) -> TranscriptRow:
        def get(key):
            i = col_idx.get(key)
            return (cells[i].strip() if (i is not None and i < len(cells)) else "")

        name = CreditAnalyzer._clean_course_name(get("name"))
        code = get("code")
        credit_s = get("credit")
        score = get("score")

        def to_float(s):
            m = re.search(r"-?\d+(?:\.\d+)?", s or "")
            return float(m.group()) if m else None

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

    @classmethod
    def rows_from_tables(cls, tables: list[list[list[str]]]) -> list[TranscriptRow]:
        """把网页抽取的表格矩阵（table -> rows -> cells）转换为成绩行。

        供教务系统爬虫复用：逐表调用 _rows_from_table，自动完成表头定位、
        列映射与双栏成绩单拆分；非成绩表会被 _rows_from_table 自然跳过。
        """
        rows: list[TranscriptRow] = []
        for table in tables or []:
            try:
                # _rows_from_table 是实例方法（内部只调用静态方法），
                # 此处把 cls 作为 self 传入以复用其表头定位/列映射逻辑。
                rows.extend(cls._rows_from_table(cls, table))
            except Exception:
                continue
        return rows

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
        return self.analyze_rows(rows, grade)

    def analyze_rows(self, rows: list[TranscriptRow], grade: int | None = None) -> dict:
        """对已解析的成绩行执行归集分析（文件上传与网页爬取共用）。"""
        matched: list[dict] = []
        unmatched: list[dict] = []
        module_sum: dict[str, float] = {}
        transcript_credit = 0.0  # 成绩单总学分（全部行）
        matched_credit = 0.0     # 匹配上培养方案的学分

        for row in rows:
            if row.credit is not None:
                transcript_credit += row.credit
            m = self.match(row, grade)
            if m is None and grade is not None:
                m = self.match(row, None)  # 跨版本回退（成绩单课程可能横跨多版方案）
            if m:
                credit = m.credit if m.credit is not None else row.credit
                credit = credit or 0.0
                matched_credit += credit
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
            "total_credit": round(transcript_credit, 2),
            "matched_credit": round(matched_credit, 2),
            "modules": [
                {"module": k, "earned": round(v, 2), "required": None, "gap": None}
                for k, v in sorted(module_sum.items(), key=lambda x: -x[1])
            ],
            "matched": matched,
            "unmatched": unmatched,
        }
