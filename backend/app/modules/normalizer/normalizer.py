"""课程实体归一化模块（实现 §4.4 与 §6.2 的两阶段五级匹配）。

职责：
    将用户问句或学分审核表格中的课程提及对齐到指定 `(major, grade)` 培养方案的标准课程：
    一阶段做精确词典最长匹配（L1 课程编码 -> L2 标准课程名 -> L3 别名）；
    二阶段对未覆盖候选短语依次做 L4 编辑距离模糊匹配与 L5 可选向量匹配，失败则返回 `method="none"`。

输入 / 输出：
    - 输入：原始文本、`grade`/`major`、匹配模式（`qa` / `credit`）及可选上下文学分/向量。
    - 输出：`EntityMatch` 列表（含匹配方法、置信度与歧义候选列表）。

上下游调用关系：
    - 上游依赖：`app.core.config`、`app.db.models.{Course, CourseAlias}`、`rapidfuzz`、`numpy`。
    - 下游调用方：`app.core.pipeline`、`app.modules.query.understanding`、`app.modules.credit.aggregator`、`app.modules.verifier.verifier`；
      `generate_aliases_for_course` 被 `app.modules.admin.service` 调用。
"""
from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass, field
from typing import Any

import numpy as np
from rapidfuzz import fuzz
from sqlalchemy.orm import Session

from app.core.config import Settings, get_settings
from app.db.models import Course, CourseAlias

# 通用短词黑名单：禁止单独作为课程别名或参与匹配，避免“实验”“导论”等词引发大面积误召回（§6.2.3）
_GENERIC_ALIAS_BLOCKLIST = {
    "导论",
    "概论",
    "基础",
    "原理",
    "技术",
    "实验",
    "实践",
    "实训",
    "设计",
    "课程",
    "专业",
    "应用",
    "系统",
    "开发",
    "数学",
    "英语",
    "体育",
}

_PAREN_RE = re.compile(r"[（(]([^）)]+)[）)]")
_CODE_TOKEN_RE = re.compile(r"\b[0-9]{3}[A-Za-z]{1,4}[0-9]{2,4}\b|\b[A-Za-z]{2,4}[0-9]{3,5}\b")
_BOOK_TITLE_RE = re.compile(r"《([^》]{2,30})》")
_BARE_COURSE_SUFFIX_RE = re.compile(
    r"([\u4e00-\u9fffA-Za-z0-9+#]{2,20})(?:这门课|这门|该课|的学分|几学分|多少学分|的学时|的先修|第几学期|什么时候开)"
)
_QA_STOP_PHRASES = {
    "这门课",
    "什么",
    "多少",
    "哪个",
    "哪些",
    "专业",
    "模块",
    "学分",
    "学时",
    "需要",
    "要求",
    "列出",
    "选课池",
    "课程",
    "各是",
    "分别是",
    "大约是",
    "大概是",
    "大概",
    "大约",
    "总计",
    "小计",
    "合计",
    "共需",
    "一共",
    "还差",
    "已修",
    "达标",
    "是否",
    "有没有",
    "帮我",
    "判定",
    "行是",
    "共是",
    "应是",
    "需是",
    "都是",
    "还是",
    "最低是",
    "表格",
    "总计行",
    "小计行",
    "合计行",
}
_QA_STOP_SUBSTRINGS = (
    "专业核心",
    "专业基础",
    "专业平台",
    "专业选修",
    "个性选修",
    "公共基础",
    "通识教育",
    "创新创业",
    "专业教育",
    "课程体系",
    "培养方案",
    "毕业要求",
    "要求",
    "课程",
    "模块",
    "总学分",
    "学位学分",
    "选修课",
    "必修课",
    "核心课",
    "平台课",
    "基础课",
    "还差",
    "已修",
    "达标",
    "判定",
    "总计",
    "小计",
    "合计",
    "未建档",
    "拓展",
    "交流",
    "实训",
    "荣誉",
    "各是",
    "分别是",
    "大约",
    "大概",
    "帮我",
)


def _is_non_course_phrase(canon: str) -> bool:
    if canon in _QA_STOP_PHRASES:
        return True
    return any(sub in canon for sub in _QA_STOP_SUBSTRINGS)


def canonicalize_course_name(text: str) -> str:
    """NFKC 归一化、移除空白并将全角括号统一为半角括号，消除排版差异。"""
    s = unicodedata.normalize("NFKC", text or "").strip()
    s = re.sub(r"\s+", "", s)
    s = s.replace("（", "(").replace("）", ")")
    return s


def strip_parens(text: str) -> str:
    """移除括号及其内容（用于生成不含版本/分册标记的简称别名）。"""
    return _PAREN_RE.sub("", text).strip()


def generate_aliases_for_course(course_name_std: str) -> list[tuple[str, str]]:
    """从标准课程名自动派生安全的归一化别名列表 `[(alias, alias_type), ...]`。"""
    aliases: list[tuple[str, str]] = []
    name = canonicalize_course_name(course_name_std)
    if not name:
        return aliases

    stripped = strip_parens(name)
    if stripped and stripped != name and len(stripped) >= 3 and stripped not in _GENERIC_ALIAS_BLOCKLIST:
        aliases.append((stripped, "abbr"))

    # 保留括号内的语言/技术或分册标识，如“面向对象程序设计(Java)”->“面向对象程序设计Java”
    m = _PAREN_RE.search(name)
    if m and stripped:
        inner = m.group(1).strip()
        if re.fullmatch(r"[A-Za-z0-9+#]+", inner):
            aliases.append((f"{stripped}{inner}", "full_name"))
        # 兼容“高等数学(1)上”->“高等数学1上”、“高等数学(1)”->“高等数学1”
        if re.fullmatch(r"\d+", inner):
            compact = _PAREN_RE.sub(inner, name)
            if compact != name:
                aliases.append((compact, "abbr"))

    # 若以 `(1)`/`(2)上` 等序号结尾且去后缀后长度 >= 4，补充无序号简称
    no_trail_num = re.sub(r"\(\d+\)[上下]?$", "", name).strip()
    if (
        no_trail_num
        and no_trail_num != name
        and len(no_trail_num) >= 4
        and no_trail_num not in _GENERIC_ALIAS_BLOCKLIST
    ):
        aliases.append((no_trail_num, "abbr"))

    # 保序去重并二次过滤泛词黑名单
    seen: set[str] = set()
    uniq: list[tuple[str, str]] = []
    for a, t in aliases:
        if a not in seen and a not in _GENERIC_ALIAS_BLOCKLIST:
            seen.add(a)
            uniq.append((a, t))
    return uniq


@dataclass
class CourseRecord:
    """词典中缓存的单个标准课程条目。"""

    course_id: int
    course_code: str
    course_name_std: str
    credit: float | None
    module_code: str | None
    major: str
    grade: int


@dataclass
class EntityMatch:
    """课程实体对齐结果，携带命中方式（L1-L5 或 none）与多义候选。"""

    surface: str
    course_code: str | None
    course_name: str | None
    method: str  # code | std_name | alias | fuzzy | vector | none
    score: float
    ambiguous: bool = False
    candidates: list[dict[str, Any]] = field(default_factory=list)
    start: int = 0
    end: int = 0


class CourseNormalizer:
    """基于 `(major, grade)` 隔离词典执行课程实体归一化。"""

    def __init__(
        self,
        db: Session | None = None,
        settings: Settings | None = None,
        *,
        courses: list[CourseRecord] | None = None,
        aliases: list[tuple[str, int]] | None = None,
    ) -> None:
        self.settings = settings or get_settings()
        self.db = db
        self._explicit_courses = courses
        self._explicit_aliases = aliases
        self._cache: dict[tuple[str, int], dict[str, Any]] = {}

    def invalidate(self) -> None:
        self._cache.clear()

    def _load_scope(self, major: str, grade: int) -> dict[str, Any]:
        key = (major, grade)
        if key in self._cache:
            return self._cache[key]

        if self._explicit_courses is not None:
            records = [
                c
                for c in self._explicit_courses
                if c.major == major and c.grade == grade
            ]
            id_to_rec = {c.course_id: c for c in records}
            alias_pairs = self._explicit_aliases or []
        elif self.db is not None:
            rows = (
                self.db.query(Course)
                .filter(Course.major == major, Course.grade == grade)
                .all()
            )
            records = [
                CourseRecord(
                    course_id=r.id,
                    course_code=r.course_code,
                    course_name_std=r.course_name_std,
                    credit=r.credit,
                    module_code=r.module_code,
                    major=r.major,
                    grade=r.grade,
                )
                for r in rows
            ]
            id_to_rec = {c.course_id: c for c in records}
            alias_rows = (
                self.db.query(CourseAlias)
                .join(Course, CourseAlias.course_id == Course.id)
                .filter(Course.major == major, Course.grade == grade)
                .all()
            )
            alias_pairs = [(ar.alias, ar.course_id) for ar in alias_rows]
        else:
            records = []
            id_to_rec = {}
            alias_pairs = []

        # 构建表面词 -> 课程列表的 L1/L2/L3 查找表
        code_map: dict[str, CourseRecord] = {}
        std_map: dict[str, list[CourseRecord]] = {}
        alias_map: dict[str, list[CourseRecord]] = {}

        for rec in records:
            code_map[rec.course_code.upper()] = rec
            canon = canonicalize_course_name(rec.course_name_std)
            std_map.setdefault(canon, []).append(rec)

        for al_surface, cid in alias_pairs:
            rec = id_to_rec.get(cid)
            if not rec:
                continue
            cal = canonicalize_course_name(al_surface)
            if not cal or len(cal) < 2 or cal in _GENERIC_ALIAS_BLOCKLIST:
                continue
            lst = alias_map.setdefault(cal, [])
            if all(x.course_code != rec.course_code for x in lst):
                lst.append(rec)

        # 执行 max_alias_expand 限幅：丢弃一对多超过阈值的过泛别名，降低歧义噪声
        alias_map = {
            k: v
            for k, v in alias_map.items()
            if len(v) <= self.settings.max_alias_expand
        }

        # 按表面词长度降序排列扫描词典，确保精确匹配时优先命中完整长词而非截断成短子串
        scan_entries: list[tuple[str, str, list[CourseRecord]]] = []
        for code, rec in code_map.items():
            scan_entries.append((code, "code", [rec]))
        for sname, recs in std_map.items():
            scan_entries.append((sname, "std_name", recs))
        for aname, recs in alias_map.items():
            if aname not in std_map:
                scan_entries.append((aname, "alias", recs))

        scan_entries.sort(key=lambda item: len(item[0]), reverse=True)

        bundle = {
            "records": records,
            "code_map": code_map,
            "std_map": std_map,
            "alias_map": alias_map,
            "scan_entries": scan_entries,
        }
        self._cache[key] = bundle
        return bundle

    def _make_match(
        self,
        surface: str,
        recs: list[CourseRecord],
        method: str,
        score: float,
        start: int = 0,
        end: int = 0,
    ) -> EntityMatch:
        ambiguous = len(recs) > 1
        primary = recs[0]
        return EntityMatch(
            surface=surface,
            course_code=primary.course_code,
            course_name=primary.course_name_std,
            method=method,
            score=round(score, 4),
            ambiguous=ambiguous,
            candidates=[
                {
                    "course_code": r.course_code,
                    "course_name": r.course_name_std,
                    "credit": r.credit,
                    "module_code": r.module_code,
                }
                for r in recs[:5]
            ],
            start=start,
            end=end,
        )

    def _longest_dict_scan(
        self, text: str, scope: dict[str, Any]
    ) -> list[EntityMatch]:
        """在归一化文本上基于长度降序与 `occupied` 占用掩码执行最长非重叠精确扫描。"""
        canon_text = canonicalize_course_name(text)
        occupied = [False] * len(canon_text)
        hits: list[EntityMatch] = []

        upper_text = canon_text.upper()
        for surface, method, recs in scope["scan_entries"]:
            haystack = upper_text if method == "code" else canon_text
            needle = surface.upper() if method == "code" else surface
            if len(needle) < 2:
                continue
            idx = 0
            while True:
                pos = haystack.find(needle, idx)
                if pos == -1:
                    break
                end = pos + len(needle)
                if not any(occupied[pos:end]):
                    for i in range(pos, end):
                        occupied[i] = True
                    hits.append(
                        self._make_match(
                            surface=canon_text[pos:end],
                            recs=recs,
                            method=method,
                            score=1.0,
                            start=pos,
                            end=end,
                        )
                    )
                idx = end
        hits.sort(key=lambda h: h.start)
        return hits

    def _extract_uncovered_phrases(
        self, text: str, exact_hits: list[EntityMatch]
    ) -> list[str]:
        """QA 模式下提取未被词典覆盖的疑似课程短语（未知课程编码、书名号及问句课程后缀），送入二阶段匹配。"""
        covered_surfaces = {h.surface for h in exact_hits}
        out: list[str] = []
        # 1. 未在词典中出现的显式课程编码（用于识别“未收录课程号”并避免幻觉答复）
        for m in _CODE_TOKEN_RE.finditer(text):
            tok = m.group(0).upper()
            if tok not in {s.upper() for s in covered_surfaces}:
                out.append(tok)

        # 2. 书名号《...》包裹的显式课程名候选
        def _maybe_add(raw_phrase: str) -> None:
            phrase = raw_phrase.strip()
            if not phrase or len(phrase) < 2:
                return
            phrase = re.sub(
                r"^(?:请问|我想问|帮我查|帮我判定一下|帮我|查一下|查询|告诉我|什么是|问一下|那|还有|我的|我)",
                "",
                phrase,
            ).strip()
            canon = canonicalize_course_name(phrase)
            if (
                not canon
                or len(canon) < 2
                or _is_non_course_phrase(canon)
                or any(canon in s or s in canon for s in covered_surfaces)
            ):
                return
            if canon not in out:
                out.append(canon)

        for m in _BOOK_TITLE_RE.finditer(text):
            _maybe_add(m.group(1))

        # 3. 仅在无精确命中也无书名号候选时，才从“XX这门课/XX多少学分”等后缀模式中提取候选
        if not exact_hits and not out:
            stripped_text = _BOOK_TITLE_RE.sub("", text)
            for m in _BARE_COURSE_SUFFIX_RE.finditer(stripped_text):
                cand = m.group(1).strip()
                # 排除“行是多少学分”等表格系动词碎片
                if cand.endswith(("行是", "共是", "应是", "需是", "都是", "是", "为", "有")) and len(cand) <= 3:
                    continue
                _maybe_add(cand)
        return out

    def scan_known_entities(
        self, text: str, grade: int, *, major: str | None = None
    ) -> list[EntityMatch]:
        """仅执行最长优先的精确词典扫描，不做启发式短语猜测（§6.1.2）。"""
        target_major = major or self.settings.default_major
        scope = self._load_scope(target_major, grade)
        return self._longest_dict_scan(text, scope)

    def normalize(
        self,
        text: str,
        grade: int,
        *,
        major: str | None = None,
        mode: str = "qa",
        ctx_credit: float | None = None,
        course_vectors: dict[str, np.ndarray] | None = None,
        query_vector: np.ndarray | None = None,
    ) -> list[EntityMatch]:
        """执行两阶段五级实体归一化（§6.2.4）。

        `credit` 模式用于单条成绩单课程校验，支持按 `ctx_credit`（学分）对同名/模糊课程消歧；
        `qa` 模式面向自由问句，先做全文最长扫描再对未覆盖短语尝试 L4/L5。
        """
        target_major = major or self.settings.default_major
        scope = self._load_scope(target_major, grade)

        # 第一阶段：L1（编码）- L2（标准名）- L3（别名）精确匹配
        if mode == "credit":
            canon_in = canonicalize_course_name(text)
            if canon_in.upper() in scope["code_map"]:
                rec = scope["code_map"][canon_in.upper()]
                return [self._make_match(text, [rec], "code", 1.0, 0, len(text))]
            if canon_in in scope["std_map"]:
                recs = scope["std_map"][canon_in]
                if ctx_credit is not None:
                    filt = [r for r in recs if r.credit is not None and abs(r.credit - ctx_credit) < 0.01]
                    if filt:
                        recs = filt
                return [self._make_match(text, recs, "std_name", 1.0, 0, len(text))]
            if canon_in in scope["alias_map"]:
                recs = scope["alias_map"][canon_in]
                if ctx_credit is not None:
                    filt = [r for r in recs if r.credit is not None and abs(r.credit - ctx_credit) < 0.01]
                    if filt:
                        recs = filt
                return [self._make_match(text, recs, "alias", 1.0, 0, len(text))]
            candidates = [text]
            results: list[EntityMatch] = []
        else:
            results = self._longest_dict_scan(text, scope)
            candidates = self._extract_uncovered_phrases(text, results)

        records: list[CourseRecord] = scope["records"]
        # 第二阶段：对未覆盖候选依次尝试 L4 模糊匹配 -> L5 向量兜底 -> none
        for raw in candidates:
            s = canonicalize_course_name(raw)
            if not s:
                continue

            # L4 rapidfuzz 编辑距离比例匹配，保留与最高分差距 < 0.03 的候选以便暴露多义性
            scored: list[tuple[float, CourseRecord]] = []
            for r in records:
                rc = canonicalize_course_name(r.course_name_std)
                ratio = fuzz.ratio(s, rc) / 100.0
                if ratio >= self.settings.fuzzy_threshold:
                    scored.append((ratio, r))
            if mode == "credit" and ctx_credit is not None:
                scored = [
                    (sc, r)
                    for sc, r in scored
                    if r.credit is not None and abs(r.credit - ctx_credit) < 0.01
                ]
            scored.sort(key=lambda x: x[0], reverse=True)
            if scored:
                top_score = scored[0][0]
                best_recs = [r for sc, r in scored if abs(sc - top_score) < 0.03][:5]
                results.append(
                    self._make_match(raw, best_recs, "fuzzy", top_score)
                )
                continue

            # L5 可选余弦向量匹配（仅在调用方传入预计算课程向量与查询向量时启用）
            if course_vectors and query_vector is not None and records:
                vec_cands: list[tuple[float, CourseRecord]] = []
                for r in records:
                    cvec = course_vectors.get(r.course_code)
                    if cvec is None:
                        continue
                    cos = float(np.dot(cvec, query_vector))
                    if cos >= self.settings.vector_threshold:
                        vec_cands.append((cos, r))
                vec_cands.sort(key=lambda x: x[0], reverse=True)
                if vec_cands:
                    results.append(
                        self._make_match(
                            raw,
                            [r for _, r in vec_cands[:5]],
                            "vector",
                            vec_cands[0][0],
                        )
                    )
                    continue

            results.append(
                EntityMatch(
                    surface=raw,
                    course_code=None,
                    course_name=None,
                    method="none",
                    score=0.0,
                )
            )

        return results
