"""培养方案版本解析与入学年月动态映射模块（§4.12）。

职责：
    依据问句年份、显式版本覆盖、入学年月（`YYYY-MM`）、请求/会话年级及最新可答版本，
    按 6 级优先级解析本次请求对应的培养方案 `(major, grade)` 或跨版本对比模式。

输入 / 输出：
    - 输入：DB 会话、`major`、`question`、`version_override`、`enrollment_ym`、`request_grade`、`session_grade`。
    - 输出：`VersionRef`（含命中版本元信息、来源标记 `source`、跨版本对比标志或缺失原因 `missing_reason`）。

上下游调用关系：
    - 上游依赖：`app.core.config`、`app.db.models.Document`。
    - 下游调用方：`app.api.routes_chat`、`app.api.routes_credit`、`app.core.pipeline`、`app.modules.gatekeeper.gatekeeper`。
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any

from sqlalchemy.orm import Session

from app.core.config import Settings, get_settings
from app.db.models import Document

_YEAR_RE = re.compile(r"(20\d{2})\s*[级版年]?")
_YM_RE = re.compile(r"^(20\d{2})-(0[1-9]|1[0-2])$")
_COMPARE_KW_RE = re.compile(r"(不同|区别|对比|比较|变化|差异|相比|改成|调整)")


@dataclass
class VersionRef:
    """培养方案版本解析结果，记录目标年级、来源优先级、跨版本对比及不可答/缺失原因。"""

    major: str
    grade: int | None
    doc_code: str | None = None
    title: str | None = None
    effective_from_ym: str | None = None
    include_unanswerable: bool = False
    is_compare: bool = False
    compare_grades: list[int] = field(default_factory=list)
    source: str = "latest"  # question | override | enrollment_ym | request | session | latest
    missing_reason: str | None = None
    available_grades: list[int] = field(default_factory=list)


class VersionResolver:
    """从问句、入学年月或会话上下文中解析目标培养方案版本。"""

    def __init__(self, settings: Settings | None = None) -> None:
        self.settings = settings or get_settings()

    def available_versions(
        self, db: Session, major: str | None = None, *, include_unanswerable: bool = False
    ) -> list[dict[str, Any]]:
        """查询已定稿（`final`）培养方案版本清单，按年级升序去重返回。"""
        target_major = major or self.settings.default_major
        q = db.query(Document).filter(
            Document.major == target_major,
            Document.doc_type == "plan",
            Document.revision_status == "final",
        )
        if not include_unanswerable:
            q = q.filter(Document.is_answerable == 1)
        docs = q.order_by(Document.grade.asc()).all()
        seen: dict[int, dict[str, Any]] = {}
        for d in docs:
            eff_ym = d.effective_from_ym or f"{d.grade:04d}-09"
            if d.grade not in seen:
                seen[d.grade] = {
                    "grade": d.grade,
                    "effective_from_ym": eff_ym,
                    "doc_code": d.doc_code,
                    "title": d.title,
                    "is_answerable": d.is_answerable,
                }
        return list(seen.values())

    def map_enrollment_ym_to_grade(
        self, db: Session, enrollment_ym: str, major: str
    ) -> tuple[int | None, str | None]:
        """基于 `documents.effective_from_ym` 将入学年月 `YYYY-MM` 动态映射到对应培养方案版次。

        采用区间向下取整语义：选择 `effective_from_ym <= 入学年月` 的最新生效版本；
        若早于最早生效版本，则返回明确错误原因而非错误回落到未来版本。
        """
        if not _YM_RE.match(enrollment_ym.strip()):
            return (None, f"入学年月格式错误: {enrollment_ym}")
        ym = enrollment_ym.strip()
        versions = self.available_versions(db, major, include_unanswerable=True)
        if not versions:
            return (None, f"{major}专业尚未入库任何培养方案")

        # Sort by effective_from_ym ascending
        versions.sort(key=lambda v: v["effective_from_ym"])
        if ym < versions[0]["effective_from_ym"]:
            return (
                None,
                f"入学年月 {ym} 早于最早生效版本（{versions[0]['effective_from_ym']}，{versions[0]['grade']}版）",
            )
        matched = versions[0]
        for v in versions:
            if v["effective_from_ym"] <= ym:
                matched = v
        return (int(matched["grade"]), None)

    def resolve(
        self,
        db: Session,
        *,
        major: str | None = None,
        question: str = "",
        version_override: int | None = None,
        enrollment_ym: str | None = None,
        request_grade: int | None = None,
        session_grade: int | None = None,
    ) -> VersionRef:
        """按 6 级优先级解析目标培养方案版本（显式对比与问句年份优先于会话默认）。"""
        target_major = major or self.settings.default_major
        all_versions = self.available_versions(db, target_major, include_unanswerable=True)
        answerable_versions = [v for v in all_versions if v["is_answerable"] == 1]
        avail_grades = [v["grade"] for v in answerable_versions] or [
            v["grade"] for v in all_versions
        ]
        by_grade = {v["grade"]: v for v in all_versions}

        # 优先检测跨版本对比意图：问句同时出现至少两个不同年份且含对比关键词
        years = []
        for m in _YEAR_RE.finditer(question or ""):
            y = int(m.group(1))
            if y not in years:
                years.append(y)
        if len(years) >= 2 and _COMPARE_KW_RE.search(question or ""):
            return VersionRef(
                major=target_major,
                grade=years[0],
                include_unanswerable=True,
                is_compare=True,
                compare_grades=years[:2],
                source="question",
                available_grades=avail_grades,
            )

        # 优先级 1：问句中显式提及单一年份
        if len(years) == 1:
            q_year = years[0]
            # 若存在同名版次则直接命中；否则若带“级”字（如“2023级”），按该年 9 月入学映射到当时生效方案
            if q_year in by_grade:
                v = by_grade[q_year]
                return VersionRef(
                    major=target_major,
                    grade=q_year,
                    doc_code=v["doc_code"],
                    title=v["title"],
                    effective_from_ym=v["effective_from_ym"],
                    include_unanswerable=True,
                    source="question",
                    available_grades=avail_grades,
                )
            mapped_g, _ = self.map_enrollment_ym_to_grade(db, f"{q_year:04d}-09", target_major)
            if mapped_g is not None and mapped_g in by_grade and re.search(rf"{q_year}\s*级", question):
                v = by_grade[mapped_g]
                return VersionRef(
                    major=target_major,
                    grade=mapped_g,
                    doc_code=v["doc_code"],
                    title=v["title"],
                    effective_from_ym=v["effective_from_ym"],
                    include_unanswerable=True,
                    source="question",
                    available_grades=avail_grades,
                )
            return VersionRef(
                major=target_major,
                grade=q_year,
                source="question",
                missing_reason=f"{q_year}级/版培养方案尚未入库",
                available_grades=avail_grades,
            )

        # 优先级 2：接口显式版本覆盖（version_override）
        if version_override is not None:
            if version_override in by_grade:
                v = by_grade[version_override]
                return VersionRef(
                    major=target_major,
                    grade=version_override,
                    doc_code=v["doc_code"],
                    title=v["title"],
                    effective_from_ym=v["effective_from_ym"],
                    include_unanswerable=True,
                    source="override",
                    available_grades=avail_grades,
                )
            return VersionRef(
                major=target_major,
                grade=version_override,
                source="override",
                missing_reason=f"{version_override}版培养方案尚未入库",
                available_grades=avail_grades,
            )

        # 优先级 3：根据入学年月动态映射生效版次
        if enrollment_ym:
            mapped_g, err = self.map_enrollment_ym_to_grade(db, enrollment_ym, target_major)
            if mapped_g is not None and mapped_g in by_grade:
                v = by_grade[mapped_g]
                return VersionRef(
                    major=target_major,
                    grade=mapped_g,
                    doc_code=v["doc_code"],
                    title=v["title"],
                    effective_from_ym=v["effective_from_ym"],
                    include_unanswerable=False,
                    source="enrollment_ym",
                    available_grades=avail_grades,
                )
            return VersionRef(
                major=target_major,
                grade=None,
                source="enrollment_ym",
                missing_reason=err or f"入学年月 {enrollment_ym} 无对应方案",
                available_grades=avail_grades,
            )

        # 优先级 4 & 5：请求级指定年级（request_grade）优先于会话级记忆（session_grade）
        for src_name, g_val in (("request", request_grade), ("session", session_grade)):
            if g_val is not None:
                if g_val in by_grade:
                    v = by_grade[g_val]
                    return VersionRef(
                        major=target_major,
                        grade=g_val,
                        doc_code=v["doc_code"],
                        title=v["title"],
                        effective_from_ym=v["effective_from_ym"],
                        include_unanswerable=False,
                        source=src_name,
                        available_grades=avail_grades,
                    )
                return VersionRef(
                    major=target_major,
                    grade=g_val,
                    source=src_name,
                    missing_reason=f"{g_val}版培养方案尚未入库",
                    available_grades=avail_grades,
                )

        # 优先级 6：兜底选用最新可答（is_answerable=1）的定稿方案
        if answerable_versions:
            v = answerable_versions[-1]
            return VersionRef(
                major=target_major,
                grade=v["grade"],
                doc_code=v["doc_code"],
                title=v["title"],
                effective_from_ym=v["effective_from_ym"],
                include_unanswerable=False,
                source="latest",
                available_grades=avail_grades,
            )

        return VersionRef(
            major=target_major,
            grade=None,
            source="latest",
            missing_reason=f"{target_major}专业尚无已入库培养方案",
            available_grades=[],
        )
