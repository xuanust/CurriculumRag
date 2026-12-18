"""Tests for AssertionVerifier (6 failure modes), Gatekeeper, and Rerank/BM25 invariants."""
from __future__ import annotations

import asyncio

from app.core.errors import (
    R_ENTITY_UNCOVERED,
    R_LOW_SCORE,
    R_OUT_OF_SCOPE,
    R_UNSUPPORTED_NUMBER,
    R_VERSION_MISSING,
)
from app.modules.gatekeeper.gatekeeper import Gatekeeper
from app.modules.normalizer.normalizer import CourseNormalizer, EntityMatch
from app.modules.query.understanding import QueryIntent
from app.modules.reranker.reranker import normalize_rerank_scores
from app.modules.retriever.retriever import Candidate
from app.modules.verifier.verifier import AssertionVerifier
from app.modules.version.resolver import VersionRef
from tests.conftest import FakeLLMProvider, seed_minimal_plans


def _cand(
    chunk_id: int,
    text: str,
    *,
    course_code: str | None = None,
    structured_json: dict | None = None,
    is_subtotal: int = 0,
    rerank_score: float | None = 0.85,
    bm25_raw: float = 3.0,
) -> Candidate:
    return Candidate(
        chunk_id=chunk_id,
        block_id=1,
        chunk_type="table_row" if structured_json else "clause",
        text=text,
        structured_json=structured_json,
        major="软件工程",
        grade=2024,
        doc_code="SE-2024-PLAN-v1",
        doc_title="软件工程专业培养方案（2024版）",
        page_no=9,
        row_no=1,
        table_no="5-3",
        course_code=course_code,
        module_code="专业基础课",
        has_inherited=0,
        is_subtotal=is_subtotal,
        path="5 课程设置",
        heading="5.3.1",
        char_start=0,
        char_end=50,
        rerank_score=rerank_score,
        bm25_raw_score=bm25_raw,
    )


def test_rerank_score_norm_preserves_zero():
    # Crucial: [0, 1] scores must NOT be sigmoid-squashed (sigmoid(0)=0.5 would defeat gate1_min_score=0.35)
    assert normalize_rerank_scores([0.0, 0.25, 0.9], mode="auto") == [0.0, 0.25, 0.9]
    # Unbounded logits outside [0, 1] still get sigmoid
    sig = normalize_rerank_scores([-2.0, 2.0], mode="auto")
    assert sig[0] < 0.2 and sig[1] > 0.8


def test_verifier_six_failure_modes(db_session):
    seed_minimal_plans(db_session)
    verifier = AssertionVerifier(llm_provider=FakeLLMProvider())
    norm = CourseNormalizer(db=db_session)

    # 1. Subtotal misuse -> refuse (while clarifying sentence passes!)
    sub_cand = _cand(
        1,
        "【专业基础课｜小计】课程名称：小计；学分：252.0。",
        structured_json={"课程名称": "小计", "学分": "252.0"},
        is_subtotal=1,
    )
    res_misuse = asyncio.run(
        verifier.verify(
            db_session,
            "专业基础课要求修满252.0学分[1]。",
            [(1, sub_cand)],
            major="软件工程",
            grade=2024,
            normalizer=norm,
            mode="rule",
        )
    )
    assert res_misuse.action == "refuse"
    assert res_misuse.code == R_UNSUPPORTED_NUMBER
    assert res_misuse.subtotal_misuse is True

    res_clarify = asyncio.run(
        verifier.verify(
            db_session,
            "表中252.0学分为选课池列出课程学分之和，非要求学分[1]。",
            [(1, sub_cand)],
            major="软件工程",
            grade=2024,
            normalizer=norm,
            mode="rule",
        )
    )
    assert res_clarify.action == "pass"

    # 2. Hedged numeric -> weak -> degrade
    ds_cand = _cand(
        2,
        "数据结构 学分：4.0；总学时：64。",
        course_code="800ZP023",
        structured_json={"课程编码": "800ZP023", "课程名称": "数据结构", "学分": "4.0", "总学时": "64"},
    )
    res_hedge = asyncio.run(
        verifier.verify(
            db_session,
            "数据结构约4.0学分[1]。",
            [(1, ds_cand)],
            major="软件工程",
            grade=2024,
            normalizer=norm,
            mode="rule",
        )
    )
    assert res_hedge.action == "degrade"

    # 3. Cross-chunk number stitching blocked by entity-chunk binding
    other_cand = _cand(
        3,
        "操作系统 学分：3.5；总学时：48。",
        course_code="800ZP026",
        structured_json={"课程编码": "800ZP026", "课程名称": "操作系统", "学分": "3.5", "总学时": "48"},
    )
    res_cross = asyncio.run(
        verifier.verify(
            db_session,
            "数据结构为3.5学分[1]。",
            [(1, ds_cand), (2, other_cand)],
            major="软件工程",
            grade=2024,
            normalizer=norm,
            mode="rule",
        )
    )
    assert res_cross.action == "refuse"
    assert res_cross.code == R_UNSUPPORTED_NUMBER

    # 4. Unit confusion (48学时 -> 48学分)
    res_unit = asyncio.run(
        verifier.verify(
            db_session,
            "数据结构为64学分[1]。",
            [(1, ds_cand)],
            major="软件工程",
            grade=2024,
            normalizer=norm,
            mode="rule",
        )
    )
    assert res_unit.action == "refuse"

    # 5. Extrapolation / fabricated conversion ("6学分相当于96学时")
    res_extrap = asyncio.run(
        verifier.verify(
            db_session,
            "数据结构96学时[1]。",
            [(1, ds_cand)],
            major="软件工程",
            grade=2024,
            normalizer=norm,
            mode="rule",
        )
    )
    assert res_extrap.action == "refuse"


def test_gatekeeper_decisions():
    gk = Gatekeeper()
    v_ok = VersionRef(major="软件工程", grade=2024, available_grades=[2020, 2024])
    v_miss = VersionRef(
        major="软件工程", grade=None, missing_reason="过早", available_grades=[2020, 2024]
    )

    # Gate 1a out_of_scope
    d_oos = gk.gate1a(
        QueryIntent("帮我排大二课表", "帮我排大二课表", False, "out_of_scope"),
        v_ok,
    )
    assert not d_oos.allowed and d_oos.refusal_code == R_OUT_OF_SCOPE

    # Gate 1a version missing
    d_vm = gk.gate1a(
        QueryIntent("数据结构几学分", "数据结构几学分", False, "factual"),
        v_miss,
    )
    assert not d_vm.allowed and d_vm.refusal_code == R_VERSION_MISSING

    # Gate 1b unknown entity
    d_unk = gk.gate1b(
        [_cand(1, "其他课程", rerank_score=0.9)],
        QueryIntent(
            "量子计算导论几学分",
            "量子计算导论几学分",
            False,
            "factual",
            entities=[EntityMatch("量子计算导论", None, None, "none", 0.0)],
            unknown_entity=True,
        ),
        v_ok,
        used_rerank=True,
    )
    assert not d_unk.allowed and d_unk.refusal_code == R_ENTITY_UNCOVERED

    # Gate 1b low rerank score
    d_low = gk.gate1b(
        [_cand(1, "无关内容", rerank_score=0.12)],
        QueryIntent("某条款", "某条款", False, "condition"),
        v_ok,
        used_rerank=True,
    )
    assert not d_low.allowed and d_low.refusal_code == R_LOW_SCORE

    # Gate 1b no_rerank uses raw BM25 threshold (not max-scaled 1.0!)
    d_bm25_low = gk.gate1b(
        [_cand(1, "弱命中", rerank_score=None, bm25_raw=0.8)],
        QueryIntent("某条款", "某条款", False, "condition"),
        v_ok,
        used_rerank=False,
    )
    assert not d_bm25_low.allowed and d_bm25_low.refusal_code == R_LOW_SCORE
