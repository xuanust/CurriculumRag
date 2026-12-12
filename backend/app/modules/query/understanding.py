"""查询理解：意图判别（规则版）＋术语归一（简化五级匹配）。

MVP 说明：
- 意图判别用关键词规则实现（factual / credit / out_of_scope / version）。
- 归一用「课程号 > 标准名 > 别名 > 模糊 > 向量」五级，MVP 聚焦前四级（向量留接口）。
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field

# 意图判别关键词（规则版）
CREDIT_HINTS = ["差多少", "还差", "已修", "还要修", "够不够", "学分汇总", "缺口", "我修了"]
OUT_OF_SCOPE_HINTS = [
    "排课", "课表", "推荐", "选哪门", "好不好", "难不难", "值不值", "就业", "薪资",
    "考研", "保研", "能不能毕业", "能否毕业", "毕业认定", "我这样能",
]
PLAN_HINTS = ["排一下", "安排", "建议选", "帮我选"]

SUB_MODULE_WORDS = ["通识", "专业教育", "专业核心", "专业选修", "实践", "公共基础", "学科基础", "创新创业", "素质拓展"]

# 全半角、空格、括号规范化
_FW = str.maketrans("（）０１２３４５６７８９ＡＢＣＤＥＦＧＨＩＪＫＬＭＮＯＰＱＲＳＴＵＶＷＸＹＺ：；，。", "()0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZ:;,.")


def canonicalize(text: str) -> str:
    """规范化：全角→半角、去空白、统一括号。"""
    t = text.translate(_FW)
    t = re.sub(r"\s+", "", t)
    t = re.sub(r"[（(].*?[)）]", "", t)  # 去括号内容
    return t


@dataclass
class EntityMatch:
    surface: str
    course_code: str | None = None
    course_name: str | None = None
    method: str = "none"  # code/std_name/alias/fuzzy/vector/none
    score: float = 0.0
    ambiguous: bool = False


@dataclass
class IntentResult:
    intent: str  # factual / credit / out_of_scope / version
    topic: str = ""
    grade: int | None = None
    entities: list[EntityMatch] = field(default_factory=list)
    version_missing: bool = False


class IntentClassifier:
    """规则版意图判别。"""

    def classify(self, question: str, grade: int | None = None) -> IntentResult:
        q = question.strip()
        # 年级缺失探测
        m = re.search(r"(20\d{2})\s*级", q)
        asked_grade = int(m.group(1)) if m else grade
        if asked_grade and asked_grade not in (2020, 2021, 2022, 2023, 2024, 2025):
            # 越界年级按版本缺失处理（由上层结合库判断）
            pass

        for hint in OUT_OF_SCOPE_HINTS:
            if hint in q:
                return IntentResult(intent="out_of_scope", topic=_topic_of(q), grade=asked_grade)

        if any(h in q for h in CREDIT_HINTS):
            return IntentResult(intent="credit", topic=_topic_of(q), grade=asked_grade)

        return IntentResult(intent="factual", topic=_topic_of(q), grade=asked_grade)


def _topic_of(q: str) -> str:
    for w in SUB_MODULE_WORDS:
        if w in q:
            return w
    return ""


class CourseNormalizer:
    """五级匹配（MVP：前四级）。"""

    def __init__(self, db_session) -> None:
        self._load(db_session)

    def _load(self, s):
        from app.db.models import Chunk

        rows = s.query(Chunk).filter(Chunk.course_code.isnot(None)).all()
        self._by_code: dict[str, dict] = {}
        self._by_name: dict[str, dict] = {}
        self._aliases: dict[str, dict] = {}
        for r in rows:
            if not r.course_code:
                continue
            name = (r.structured_json and _name_from_json(r.structured_json)) or ""
            if r.course_code:
                self._by_code[r.course_code] = {"name": name, "grade": r.grade}
            if name:
                key = canonicalize(name)
                self._by_name.setdefault(key, {"name": name, "grade": r.grade, "code": r.course_code})

    def normalize(self, surface: str, grade: int | None = None, ctx_credit: float | None = None) -> EntityMatch:
        s = canonicalize(surface)
        # L1 课程号（8 位数字）
        m = re.fullmatch(r"(\d{6,10})", s)
        if m and m.group(1) in self._by_code:
            e = self._by_code[m.group(1)]
            return EntityMatch(surface, m.group(1), e.get("name"), "code", 1.0)
        # L2 标准名
        if s in self._by_name:
            e = self._by_name[s]
            return EntityMatch(surface, e.get("code"), e.get("name"), "std_name", 1.0)
        # L3 别名（MVP 用去括号名作为隐式别名）
        for key, e in self._by_name.items():
            if key and (s == key or key in s or s in key):
                if grade and e.get("grade") != grade:
                    continue
                return EntityMatch(surface, e.get("code"), e.get("name"), "alias", 0.95)
        # L4 模糊
        best = self._fuzzy(s, grade)
        if best:
            return EntityMatch(surface, best.get("code"), best.get("name"), "fuzzy", best["score"])
        return EntityMatch(surface=surface, method="none")

    def _fuzzy(self, s: str, grade: int | None) -> dict | None:
        from rapidfuzz import fuzz

        best = None
        for key, e in self._by_name.items():
            if grade and e.get("grade") != grade:
                continue
            score = fuzz.ratio(s, key) / 100.0
            if best is None or score > best["score"]:
                best = {"code": e.get("code"), "name": e.get("name"), "score": score}
        if best and best["score"] >= 0.86:
            return best
        return None


def _name_from_json(structured_json: str) -> str:
    import json

    try:
        d = json.loads(structured_json)
        return d.get("course_name", "") or ""
    except Exception:
        return ""
