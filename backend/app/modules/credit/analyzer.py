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
        """解析 CSV / Excel 成绩文件。"""
        name = (filename or "").lower()
        if name.endswith((".xlsx", ".xls")):
            return self._parse_xlsx(content)
        return self._parse_csv(content)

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
