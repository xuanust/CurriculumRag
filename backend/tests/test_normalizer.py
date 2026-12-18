"""Tests for CourseNormalizer 2-stage 5-level matching and credit disambiguation."""
from __future__ import annotations

from app.modules.normalizer.normalizer import (
    CourseNormalizer,
    CourseRecord,
    generate_aliases_for_course,
)


def test_alias_generation_blocks_generic():
    aliases = dict(generate_aliases_for_course("面向对象程序设计（Java）"))
    assert "面向对象程序设计" in aliases
    assert "面向对象程序设计Java" in aliases
    # Generic short word alone must never be generated
    assert "导论" not in dict(generate_aliases_for_course("导论"))


def test_normalizer_qa_and_credit_disambiguation():
    courses = [
        CourseRecord(1, "800ZP017", "数字逻辑", 3.5, "专业基础课", "软件工程", 2024),
        CourseRecord(2, "800ZX001", "数字逻辑设计", 2.0, "专业选修课", "软件工程", 2024),
        CourseRecord(3, "800ZP023", "数据结构与算法（含实验）", 4.0, "专业基础课", "软件工程", 2024),
        CourseRecord(4, "800ZP005", "数据结构", 3.5, "专业平台课", "软件工程", 2020),
    ]
    aliases = [("数据结构与算法", 3)]
    norm = CourseNormalizer(courses=courses, aliases=aliases)

    # QA mode: exact alias hit + unknown course phrase detection
    hits = norm.normalize("数据结构与算法几学分？", 2024, major="软件工程", mode="qa")
    assert len(hits) == 1
    assert hits[0].course_code == "800ZP023"
    assert hits[0].method == "alias"

    unk = norm.normalize("《量子计算导论》这门课几学分？", 2024, major="软件工程", mode="qa")
    assert any(u.method == "none" and "量子计算导论" in u.surface for u in unk)

    # Module-level query must NOT be flagged as an unknown course entity
    mod_q = norm.normalize("专业核心课程要求多少学分？", 2024, major="软件工程", mode="qa")
    assert not any(u.method == "none" for u in mod_q)

    # Grade isolation: 2020 has 3.5 credit 数据结构, not 800ZP023
    hits_20 = norm.normalize("数据结构几学分？", 2020, major="软件工程", mode="qa")
    assert hits_20[0].course_code == "800ZP005"

    # Credit mode: fuzzy match gated by ctx_credit
    cred_hit = norm.normalize(
        "数字逻辑设计课", 2024, major="软件工程", mode="credit", ctx_credit=2.0
    )
    assert cred_hit[0].course_code == "800ZX001"
    assert cred_hit[0].method == "fuzzy"

    # Wrong ctx_credit must prevent fuzzy mis-match
    cred_miss = norm.normalize(
        "数字逻辑设计课", 2024, major="软件工程", mode="credit", ctx_credit=5.0
    )
    assert cred_miss[0].method == "none"
