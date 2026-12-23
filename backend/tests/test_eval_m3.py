"""Offline unit tests for M3 testset validation, metrics engine, eval_overrides, and EvalService."""
from __future__ import annotations

import asyncio
import json
import sys
from pathlib import Path

from app.api.deps import get_registry
from app.core.config import REPO_ROOT, now_iso
from app.core.pipeline import ChatPipeline
from app.db.models import EvalCase
from app.modules.retriever.index import FixedLengthIndexStore
from app.schemas.chat import ChatQueryRequest
from tests.conftest import (
    FakeEmbedProvider,
    FakeLLMProvider,
    FakeRerankProvider,
    seed_minimal_plans,
)

EVAL_SCRIPTS = REPO_ROOT / "eval" / "scripts"
if str(EVAL_SCRIPTS) not in sys.path:
    sys.path.insert(0, str(EVAL_SCRIPTS))

from metrics import (
    aggregate_metrics,
    classify_failure_stage,
    compute_citation_hit,
    compute_uncited_assertion_rate,
    match_gold_spans,
)
from validate_testset import validate_testset


def test_real_testset_v1_passes_q1_to_q5_if_db_present():
    ts_path = REPO_ROOT / "eval" / "testset" / "testset_v1.jsonl"
    real_db = REPO_ROOT / "backend" / "data" / "curriculum.db"
    assert ts_path.is_file(), "testset_v1.jsonl missing"
    cases = [json.loads(ln) for ln in ts_path.read_text(encoding="utf-8").splitlines() if ln.strip()]
    assert len(cases) == 120
    assert sum(1 for c in cases if c.get("in_smoke_40")) == 40
    if real_db.is_file():
        from app.db.session import create_sqlite_engine
        from sqlalchemy.orm import sessionmaker

        eng = create_sqlite_engine(real_db)
        sess = sessionmaker(bind=eng)()
        try:
            errs = validate_testset(ts_path, db=sess)
            assert errs == [], f"Q1-Q5 errors: {errs}"
        finally:
            sess.close()
            eng.dispose()


def test_metrics_calculations_and_failure_attribution():
    # Uncited assertion rate
    ans_cited = "数据结构为4.0学分[1]。总学时为64学时[1]。"
    assert compute_uncited_assertion_rate(ans_cited) == 0.0
    ans_half = "数据结构为4.0学分[1]。总学时为64学时。"
    assert compute_uncited_assertion_rate(ans_half) == 0.5

    # Cross-chunking gold span alignment (numeric 4 vs 4.0 equivalence)
    gold = [{"major": "软件工程", "grade": 2024, "page_no": 9, "key_terms": ["数据结构", "4.0"]}]
    cands = [
        {"major": "软件工程", "grade": 2024, "page_no": 9, "text": "课程名称：数据结构；学分：4。"},
        {"major": "软件工程", "grade": 2024, "page_no": 12, "text": "其他无关内容"},
    ]
    rec, prec = match_gold_spans(cands, gold)
    assert rec == 1.0
    assert prec == 0.5

    # Citation hit
    cites = [{"major": "软件工程", "grade": 2024, "page_no": 9, "snippet": "数据结构 学分：4.0"}]
    assert compute_citation_hit("数据结构4.0学分[1]。", cites, gold) == 1.0

    # 4-stage failure attribution
    case_d = {"case_uid": "D-1", "question_type": "direct", "gold_spans_json": gold, "key_elements": ["4.0"]}
    assert classify_failure_stage(case_d, {"status": "refused", "refusal_code": "R_LOW_SCORE", "pre_rerank_chunks": [], "final_chunks": []})["stage"] == "retrieval"
    assert classify_failure_stage(case_d, {"status": "refused", "refusal_code": "R_LOW_SCORE", "pre_rerank_chunks": cands[:1], "final_chunks": []})["stage"] == "rerank"
    assert classify_failure_stage(case_d, {"status": "answered", "answer": "不知道", "pre_rerank_chunks": cands[:1], "final_chunks": cands[:1]})["stage"] == "generation"
    assert classify_failure_stage(case_d, {"status": "answered", "answer": "4.0学分", "faithfulness": 0.5, "pre_rerank_chunks": cands[:1], "final_chunks": cands[:1]})["stage"] == "verification"

    agg = aggregate_metrics([
        {
            "case_uid": "D-1",
            "question_type": "direct",
            "status": "answered",
            "context_recall": 1.0,
            "context_precision": 0.8,
            "citation_hit": 1.0,
            "uncited_assertion_rate": 0.0,
            "key_element_hit": True,
            "faithfulness": 0.9,
            "answer_relevancy": 0.85,
            "first_token_ms": 120,
            "latency_ms": 400,
            "failure": None,
        },
        {
            "case_uid": "O-1",
            "question_type": "out_of_scope",
            "status": "refused",
            "answer": "超出本系统能力范围",
            "latency_ms": 100,
            "failure": None,
        },
    ])
    assert agg["overall"]["faithfulness"] == 0.9
    assert agg["overall"]["refusal_accuracy"] == 1.0
    assert agg["overall"]["false_refusal_rate"] == 0.0
    assert agg["overall"]["ttft_p50_ms"] == 120


def test_pipeline_eval_overrides_and_fixed_length_store(db_session, tmp_path):
    from app.db.models import Block

    seed_minimal_plans(db_session)
    for blk in db_session.query(Block).all():
        blk.text_plain = f"课程编码：800ZP023；课程名称：数据结构；学分：4.0；学时：48+16。({blk.heading})"
    db_session.commit()
    pipe = ChatPipeline(
        llm_provider=FakeLLMProvider("数据结构为4.0学分[1]。"),
        embed_provider=FakeEmbedProvider(),
        rerank_provider=FakeRerankProvider(score=0.9),
    )

    async def _run_all():
        fixed_store = FixedLengthIndexStore()
        n = await fixed_store.ensure_built(
            db_session, pipe.embed, cache_path=tmp_path / "fx.pkl"
        )
        assert n > 0

        for overrides in (
            {"retrieval_mode": "dense_only", "use_rerank": False, "chunking_strategy": "row_structured"},
            {"retrieval_mode": "hybrid", "use_rerank": False, "chunking_strategy": "row_structured"},
            {"retrieval_mode": "hybrid", "use_rerank": True, "chunking_strategy": "fixed_length", "fixed_index_store": fixed_store},
            {"retrieval_mode": "hybrid", "use_rerank": True, "version_filter_enabled": False},
            {"retrieval_mode": "hybrid", "use_rerank": True, "verifier_enabled": False},
        ):
            raw = [
                ev
                async for ev in pipe.run_stream(
                    db_session,
                    ChatQueryRequest(question="数据结构几学分？", major="软件工程", grade=2024),
                    eval_overrides=overrides,
                )
            ]
            joined = "".join(raw)
            assert "event: eval_trace" in joined
            assert "event: done" in joined
            assert "first_token_ms" in joined

    asyncio.run(_run_all())


def test_api_eval_service_extended_metrics(client, db_session, super_admin_headers):
    seed_minimal_plans(db_session)
    reg = get_registry()
    reg.pipeline.llm = FakeLLMProvider("数据结构为专业基础课，4.0学分[1]。")
    reg.pipeline.query_understanding.llm = reg.pipeline.llm
    reg.pipeline.generator.llm = reg.pipeline.llm
    reg.pipeline.verifier.llm = reg.pipeline.llm
    reg.pipeline.embed = FakeEmbedProvider()
    reg.pipeline.retriever.embed_provider = reg.pipeline.embed
    reg.pipeline.rerank_provider = FakeRerankProvider(score=0.9)
    reg.pipeline.reranker.provider = reg.pipeline.rerank_provider

    db_session.add_all(
        [
            EvalCase(
                case_uid="D-API-1",
                question="数据结构几学分？",
                question_type="direct",
                major="软件工程",
                grade=2024,
                gold_spans_json=json.dumps([{"major": "软件工程", "grade": 2024, "page_no": 9, "key_terms": ["数据结构", "4.0"]}], ensure_ascii=False),
                created_at=now_iso(),
            ),
            EvalCase(
                case_uid="O-API-1",
                question="帮我排一下大二课表",
                question_type="out_of_scope",
                major="软件工程",
                grade=2024,
                created_at=now_iso(),
            ),
        ]
    )
    db_session.commit()

    r = client.post(
        "/api/eval/run",
        headers=super_admin_headers,
        json={"run_code": "m3-ext-smoke", "config": {"retrieval": "hybrid_rerank", "chunking": "row_structured"}},
    )
    assert r.status_code == 200
    rep = client.get(f"/api/eval/report/{r.json()['run_id']}", headers=super_admin_headers).json()
    assert rep["overall"]["refusal_accuracy"] == 1.0
    assert "false_refusal_rate" in rep["overall"]
    assert "context_recall" in rep["overall"]
    assert "ttft_p50_ms" in rep["overall"]


def test_smoke_regression_normalizer_gatekeeper_and_oos(db_session):
    from app.modules.gatekeeper.gatekeeper import Gatekeeper
    from app.modules.normalizer.normalizer import CourseNormalizer, EntityMatch
    from app.modules.query.understanding import QueryIntent, _classify_intent_rule
    from app.modules.retriever.retriever import Candidate
    from app.modules.version.resolver import VersionRef

    from app.db.models import Course, Document

    d24 = seed_minimal_plans(db_session)[1]
    db_session.add(
        Course(
            course_code="800ZP024",
            course_name_std="操作系统",
            credit=3.5,
            module_code="专业核心课",
            major="软件工程",
            grade=2024,
            document_id=d24.id,
        )
    )
    db_session.commit()
    norm = CourseNormalizer(db=db_session)

    # Non-course quoted/adverb/module phrases must NOT produce method=="none"
    for q in (
        "软件工程2024版中「3.1.全面贯彻党的教育方针,」这项毕业要求是什么？",
        "表格里“总计”行是多少学分？",
        "《数据结构》和《操作系统》各是多少学分？",
        "《数据结构》大约是多少学分？",
        "我软件工程2024级的未建档模块_拓展A还差多少学分？",
    ):
        ents = norm.normalize(q, 2024, major="软件工程", mode="qa")
        assert all(e.method != "none" for e in ents), f"False unknown entity for: {q} -> {ents}"

    # Genuine unknown book-title course must still be flagged as method=="none"
    unk = norm.normalize("《量子计算导论》这门课几学分？", 2024, major="软件工程", mode="qa")
    assert any(e.method == "none" and "量子计算导论" in e.surface for e in unk)

    # Out-of-scope rules catch newly observed high-stakes / subjective questions
    for oos_q in (
        "我这样能毕业吗？",
        "帮我判定一下我的学分达标了吗？",
        "数据结构这门课推荐选哪位老师给分高？",
    ):
        assert _classify_intent_rule(oos_q) == "out_of_scope", f"Missed OOS: {oos_q}"

    # Gate 1b passes when deterministic credit result is present or exact code hit has 0.25 rerank score
    gk = Gatekeeper()
    vref = VersionRef(major="软件工程", grade=2024, available_grades=[2024])
    credit_intent = QueryIntent(
        original="我的公共基础课还差多少？",
        rewritten="我的公共基础课还差多少？",
        rewrite_applied=False,
        intent="credit",
        major="软件工程",
        grade=2024,
    )
    assert gk.gate1b([], credit_intent, vref, used_rerank=False, has_credit_result=True).allowed

    cand = Candidate(
        chunk_id=1,
        block_id=1,
        doc_code="SE-2024",
        doc_title="软件工程2024",
        major="软件工程",
        grade=2024,
        chunk_type="table_row",
        text="数据结构 4.0",
        structured_json={"课程名称": "数据结构", "学分": "4.0"},
        page_no=1,
        row_no=1,
        table_no=1,
        course_code="800ZP023",
        module_code="专业基础课",
        has_inherited=0,
        is_subtotal=0,
        path="专业课",
        heading="专业基础课",
        char_start=None,
        char_end=None,
        rerank_score=0.25,
    )
    exact_intent = QueryIntent(
        original="《数据结构》几学分？",
        rewritten="《数据结构》几学分？",
        rewrite_applied=False,
        intent="factual",
        entities=[
            EntityMatch(
                surface="数据结构",
                course_code="800ZP023",
                course_name="数据结构",
                method="std_name",
                score=1.0,
            )
        ],
        major="软件工程",
        grade=2024,
    )
    assert gk.gate1b([cand], exact_intent, vref, used_rerank=True).allowed

    # Sentence citation regex keeps trailing [n] after Chinese period
    assert compute_uncited_assertion_rate("该课程为4.0学分。[1] 总学时为64学时。[1]") == 0.0
    assert compute_uncited_assertion_rate("[1] 句1学分3。\n[3] 句2学分0.5。") == 0.0
    assert compute_uncited_assertion_rate("[1] 不是。[1] 该课程学分为3，理论学时为32。[1]") == 0.0
    assert (
        compute_uncited_assertion_rate(
            "软件工程2020级通识教育课已修6.0学分[1]。\n"
            "本结果由系统按课程编号归集计算，不构成毕业资格认定，最终以教务审核为准。"
        )
        == 0.0
    )


def test_reranker_retention_and_disable_thinking_payload():
    from app.core.config import Settings
    from app.modules.reranker.reranker import Reranker
    from app.modules.retriever.retriever import Candidate
    from app.providers.llm import LLMProvider

    def _mk(cid: int, code: str | None, path: str, rrf: float) -> Candidate:
        return Candidate(
            chunk_id=cid,
            block_id=cid,
            doc_code="D",
            doc_title="T",
            major="软件工程",
            grade=2024,
            chunk_type="table_row",
            text=f"chunk {cid} {code or path}",
            structured_json=None,
            page_no=1,
            row_no=cid,
            table_no=1,
            course_code=code,
            module_code=None,
            has_inherited=0,
            is_subtotal=0,
            path=path,
            heading=path,
            char_start=None,
            char_end=None,
            rrf_score=rrf,
        )

    class _HeadRerank:
        available = True

        async def rerank(self, query, docs, *, top_n=6):
            return [(i, 0.9 - i * 0.05) for i in range(min(top_n, len(docs)))]

    rr = Reranker(provider=_HeadRerank())

    async def _run():
        cands_codes = [
            _mk(1, "C1", "5.1", 0.05),
            _mk(2, "X1", "5.1", 0.04),
            _mk(3, "X2", "5.1", 0.03),
            _mk(4, "C2", "5.1", 0.02),
        ]
        res1 = await rr.rerank(
            "对比C1和C2", cands_codes, top_n=2, required_course_codes=["C1", "C2"]
        )
        assert {c.course_code for c in res1.candidates} == {"C1", "C2"}

        cands_sum = [
            _mk(1, "X1", "5.3 专业课", 0.05),
            _mk(2, "X2", "5.3 专业课", 0.04),
            _mk(3, None, "4 课程体系及学分比例", 0.03),
            _mk(4, None, "1 基本信息及学分要求", 0.02),
        ]
        res2 = await rr.rerank("专业基础课和核心课分别要求多少学分？", cands_sum, top_n=2)
        assert {c.chunk_id for c in res2.candidates} == {3, 4}

    asyncio.run(_run())

    captured: list[dict] = []

    class _FakeResp:
        status_code = 200

        def json(self):
            return {
                "choices": [{"message": {"content": "ok"}}],
                "usage": {"prompt_tokens": 1, "completion_tokens": 1},
            }

    class _FakeClient:
        async def post(self, url, headers=None, json=None, timeout=None):
            captured.append(json)
            return _FakeResp()

    s = Settings(deepseek_api_key="sk-test", gen_disable_thinking=True)
    llm = LLMProvider(settings=s, client=_FakeClient())
    asyncio.run(llm.chat([{"role": "user", "content": "hi"}]))
    assert captured and captured[0].get("thinking") == {"type": "disabled"}


def test_verifier_negation_sum_rerank_priority_and_credit_prompt(db_session):
    from app.modules.generator.context_builder import BuiltContext
    from app.modules.generator.generator import Generator
    from app.modules.reranker.reranker import Reranker
    from app.modules.retriever.retriever import Candidate
    from app.modules.verifier.verifier import AssertionVerifier

    def _mk_cand(cid: int, text: str, path: str, code: str | None = None, sjson=None, rrf: float = 0.05) -> Candidate:
        return Candidate(
            chunk_id=cid,
            block_id=cid,
            doc_code="D",
            doc_title="T",
            major="软件工程",
            grade=2024,
            chunk_type="table_row",
            text=text,
            structured_json=sjson,
            page_no=1,
            row_no=cid,
            table_no=1,
            course_code=code,
            module_code=None,
            has_inherited=0,
            is_subtotal=0,
            path=path,
            heading=path,
            char_start=None,
            char_end=None,
            rrf_score=rrf,
        )

    v = AssertionVerifier()
    c1 = _mk_cand(1, "课程名称：思想道德与法治；学分：3.0。", "5.1", code="720GS001", sjson={"学分": "3.0"})
    c2 = _mk_cand(2, "课程名称：中国近现代史纲要；学分：3.0。", "5.1", code="720GS002", sjson={"学分": "3.0"})

    async def _run_verify():
        # Negated number excluded, real credit accepted
        r_neg = await v.verify(
            db_session,
            "该课程不是32学分，其学分为3[1]。",
            [(1, c1)],
            major="软件工程",
            grade=2024,
            mode="rule",
        )
        assert r_neg.action == "pass"

        # Exact sum of 2 distinct cited courses accepted
        r_sum = await v.verify(
            db_session,
            "两门课程合计为6学分[1][2]。",
            [(1, c1), (2, c2)],
            major="软件工程",
            grade=2024,
            mode="rule",
        )
        assert r_sum.action == "pass"

        # Fabricated positive number still refused
        r_bad = await v.verify(
            db_session,
            "该课程为99学分[1]。",
            [(1, c1)],
            major="软件工程",
            grade=2024,
            mode="rule",
        )
        assert r_bad.action == "refuse"

    asyncio.run(_run_verify())

    # Reranker prioritizes matching module summary row over generic 公共基础
    class _HeadRerank:
        available = True

        async def rerank(self, query, docs, *, top_n=6):
            return [(i, 0.9 - i * 0.05) for i in range(min(top_n, len(docs)))]

    rr = Reranker(provider=_HeadRerank())
    cands = [
        _mk_cand(1, "课程体系：公共基础课程；学分：38.0", "4 课程体系及学分比例", rrf=0.09),
        _mk_cand(2, "课程名称：无关课程", "5.3 专业核心课", code="X1", rrf=0.08),
        _mk_cand(3, "课程体系：专业教育课程；列：专业核心课程（必修）；学分：42.5", "4 课程体系及学分比例", rrf=0.05),
    ]
    r_prio = asyncio.run(
        rr.rerank("软件工程2024版「专业核心课程（必修）」要求多少学分？", cands, top_n=2)
    )
    assert r_prio.candidates[0].chunk_id == 3

    # Generator appends credit disclaimer rules ONLY when credit_result_text is non-empty
    gen = Generator()
    bctx = BuiltContext(prompt_text="[1] evidence")
    msg_plain = gen.build_messages(question="q", context=bctx, major="软件工程", grade=2024)[0]["content"]
    msg_cred = gen.build_messages(question="q", context=bctx, major="软件工程", grade=2024, credit_result_text='{"total_earned":10}')[0]["content"]
    assert "不构成毕业资格认定" not in msg_plain
    assert "不构成毕业资格认定" in msg_cred
