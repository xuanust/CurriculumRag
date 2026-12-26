"""Tests for Credit paste parser, Excel/CSV parser, PDF rejection, 4-level mapping, and reconciliation."""
from __future__ import annotations

import io
from pathlib import Path

import openpyxl
import pytest
import yaml

from app.core.config import REPO_ROOT
from app.core.errors import AppError
from app.modules.credit.aggregator import MANDATORY_DISCLAIMER, CreditAggregator
from app.modules.credit.file_parser import parse_transcript_file
from app.modules.credit.paste_parser import parse_paste_transcript
from app.schemas.admin import BaselineInput
from app.modules.admin.service import DocumentAdminService
from tests.conftest import seed_minimal_plans


def test_parse_paste_html_and_text_state_machine_with_truncation():
    html = """
    <table>
      <tr><th>序号</th><th>开课学期</th><th>课程编号</th><th>课程名称</th><th>学分</th><th>总学时</th><th>成绩</th><th>绩点</th><th>考试性质</th><th>课程属性</th><th>课程性质</th></tr>
      <tr><td>1</td><td>2023-2024秋季学期</td><td>720GS001</td><td>思想道德与法治</td><td>3.0</td><td>48</td><td>85</td><td>3.7</td><td>正常考试</td><td>必修</td><td>公共基础课程/思政类</td></tr>
      <tr><td>2</td><td>2023-2024秋季学期</td><td>800ZP023</td><td>数据结构</td><td>4.0</td><td>64</td><td>88</td><td>4.0</td><td>正常考试</td><td>必修</td><td>专业类平台课</td></tr>
      <tr><td>3</td><td>2023-2024春季学期</td><td>620GT001</td><td>体育（1）</td><td>1.0</td><td>32</td><td>P</td><td></td><td>正常考试</td><td></td><td></td></tr>
    </table>
    """
    res = parse_paste_transcript(html=html, text="")
    assert res.added_count == 2
    assert len(res.incomplete_rows) == 1
    assert res.incomplete_rows[0].course_name == "体育（1）"

    # Incremental append via plain-text anchor state machine + dedup
    plain = """
1
2023-2024秋季学期
720GS001
思想道德与法治
马克思主义学院
85
3.0
48
3.7
正常考试
必修
公共基础课程/思政类
3
2023-2024春季学期
620GT001
体育（1）
体育学院
P
1.0
32
0
正常考试
必修
公共基础课程/军事体育类
"""
    res2 = parse_paste_transcript(html=None, text=plain, existing_rows=res.parsed_rows)
    assert res2.added_count == 1
    assert res2.dedup_skipped == 1
    assert len(res2.parsed_rows) == 3


def test_file_parser_csv_xlsx_and_reject_pdf():
    # Reject PDF/DOCX transcript uploads explicitly
    with pytest.raises(AppError) as exc_info:
        parse_transcript_file("transcript.pdf", b"%PDF-1.4")
    assert exc_info.value.code == "UNSUPPORTED_TRANSCRIPT_FORMAT"

    # CSV upload
    csv_bytes = (
        "课程编号,课程名称,学分,成绩,考试性质,课程属性,课程性质\n"
        "720GS001,思想道德与法治,3.0,82,正常考试,必修,公共基础课程/思政类\n"
    ).encode("utf-8-sig")
    rows_csv = parse_transcript_file("t.csv", csv_bytes)
    assert len(rows_csv) == 1
    assert rows_csv[0].credit == 3.0

    # XLSX upload
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.append(["课程编号", "课程名称", "学分", "成绩", "考试性质", "课程属性", "课程性质"])
    ws.append(["800ZP023", "数据结构", 4.0, 90, "正常考试", "必修", "专业基础课程"])
    buf = io.BytesIO()
    wb.save(buf)
    rows_xlsx = parse_transcript_file("t.xlsx", buf.getvalue())
    assert len(rows_xlsx) == 1
    assert rows_xlsx[0].course_code == "800ZP023"


def test_credit_aggregation_retake_failed_baseline_and_conservation(db_session):
    seed_minimal_plans(db_session)
    admin = DocumentAdminService()
    admin.upsert_baseline(
        db_session,
        BaselineInput(
            major="软件工程",
            grade=2024,
            module_code="专业基础课",
            module_name="专业基础课",
            required_credit=54.5,
            source_doc_code="SE-2024-PLAN-v1",
            evidence_text="专业基础课（必修）：54.5 学分",
            status="confirmed",
        ),
    )

    paste_rows = parse_paste_transcript(
        html="""
        <table>
          <tr><th>序号</th><th>开课学期</th><th>课程编号</th><th>课程名称</th><th>学分</th><th>成绩</th><th>考试性质</th><th>课程属性</th><th>课程性质</th></tr>
          <tr><td>1</td><td>2024-2025秋季学期</td><td>800ZP023</td><td>数据结构</td><td>4.0</td><td>52</td><td>正常考试</td><td>必修</td><td>专业基础课程</td></tr>
          <tr><td>2</td><td>2024-2025春季学期</td><td>800ZP023</td><td>数据结构</td><td>4.0</td><td>86</td><td>重修一</td><td>必修</td><td>专业基础课程</td></tr>
          <tr><td>3</td><td>2024-2025秋季学期</td><td>720GS001</td><td>思想道德与法治</td><td>3.0</td><td>78</td><td>正常考试</td><td>必修</td><td>公共基础课程/思政类</td></tr>
          <tr><td>4</td><td>2024-2025秋季学期</td><td>999XX001</td><td>高数挂科样本</td><td>5.0</td><td>45</td><td>正常考试</td><td>必修</td><td>专业基础课程</td></tr>
        </table>
        """,
        text="",
    ).parsed_rows

    agg = CreditAggregator()
    agg.import_transcript(
        db_session,
        student_hash="stu_001",
        major="软件工程",
        grade=2024,
        rows=paste_rows,
    )
    summary = agg.summarize(db_session, "stu_001", grade=2024, major="软件工程")

    # 800ZP023 (4.0 passed + 4.0 failed), 720GS001 (3.0 passed), 999XX001 (5.0 failed)
    assert summary.total_earned == 7.0
    assert summary.reconciliation.raw_total_credit == 16.0
    assert summary.reconciliation.failed_excluded == 9.0
    assert summary.reconciliation.passed is True
    assert summary.disclaimer == MANDATORY_DISCLAIMER

    # No "passed" boolean field on modules
    for m in summary.modules:
        dumped = m.model_dump()
        assert "passed" not in dumped
        if m.module_code == "专业基础课":
            assert m.required_credit == 54.5
            assert m.gap == 50.5
        if m.module_code == "公共基础课":
            assert m.required_credit is None
            assert m.gap is None
            assert m.baseline_status == "missing"


def test_real_ncu_16col_transcript_paste_and_2020_aggregation(db_session):
    seed_minimal_plans(db_session)
    bl_data = yaml.safe_load(
        (REPO_ROOT / "baselines" / "official_baselines.yaml").read_text(encoding="utf-8")
    )
    se20_items = [
        BaselineInput(**e)
        for e in bl_data["items"]
        if e["major"] == "软件工程" and e["grade"] == 2020
    ]
    admin = DocumentAdminService()
    admin.import_baselines(db_session, se20_items)

    raw_txt = (REPO_ROOT / "docs" / "测试成绩单.txt").read_text(encoding="utf-8")
    parsed = parse_paste_transcript(html=None, text=raw_txt)
    assert len(parsed.parsed_rows) == 61
    assert [w.seq for w in parsed.incomplete_rows] == [20, 40, 60, 65]

    by_seq = {r.seq: r for r in parsed.parsed_rows}
    assert by_seq[2].credit == 1.0 and by_seq[2].score_raw == "P"
    assert by_seq[23].credit == 2.0 and by_seq[23].score_num == 65.0
    assert by_seq[30].credit == 2.0 and by_seq[30].score_num == 60.0
    assert by_seq[31].credit == 3.0 and by_seq[31].score_num == 80.0
    assert by_seq[52].credit == 2.0 and by_seq[52].score_num == 20.0
    assert by_seq[53].credit == 1.0 and by_seq[53].score_raw == "C"
    assert by_seq[59].credit == 4.0 and by_seq[59].score_num == 29.0

    agg = CreditAggregator()
    agg.import_transcript(
        db_session,
        student_hash="stu_real_se23",
        major="软件工程",
        grade=2020,
        rows=parsed.parsed_rows,
    )
    summary = agg.summarize(db_session, "stu_real_se23", grade=2020, major="软件工程")
    assert summary.reconciliation.raw_total_credit == 129.5
    assert summary.reconciliation.failed_excluded == 9.5
    assert summary.reconciliation.earned_credit == 120.0
    assert summary.reconciliation.diff == 0.0
    assert summary.reconciliation.passed is True
    assert summary.unmatched == []
    assert summary.baseline_missing == []
    assert all(m.baseline_status == "confirmed" for m in summary.modules)

    by_mod = {m.module_code: m for m in summary.modules}
    assert by_mod["公共基础课"].earned_credit == 52.5 and by_mod["公共基础课"].gap == 0.0
    assert by_mod["非学位课程"].earned_credit == 3.0 and by_mod["非学位课程"].gap == 3.0

    # GPA excludes pass/fail P courses; failed courses & gen-ed breakdown accurate
    assert summary.gpa_summary is not None
    assert summary.gpa_summary.weighted_gpa is not None
    assert summary.gpa_summary.weighted_avg_score is not None
    # Total raw 129.5 minus P courses (军事技能2 + 劳动1 + WPS2 = 5.0) = 124.5 GPA credits
    assert summary.gpa_summary.gpa_credits == 124.5
    failed_names = {c["course_name"] for c in summary.failed_courses}
    assert {"计算机组成原理", "家具设计与赏析", "计算机系统基础"}.issubset(failed_names)
    gen_ed_cats = {g["category"] for g in summary.gen_ed_breakdown}
    assert not any("公共艺术与审美鉴赏" in c for c in gen_ed_cats)
    assert any("数字技术与人工智能" in c for c in gen_ed_cats)

    # Chat profile includes all 5 passed 个性选修课 & distinguishes missing required vs elective pool
    profile = agg.build_chat_profile(
        db_session,
        "stu_real_se23",
        grade=2020,
        major="软件工程",
        question="我的个性选修学过的课都有哪些？还需要修哪些必修课？",
    )
    # Raw .txt paste has 61 complete rows (row 60 软件界面艺术设计 is truncated), yielding 4 passed 个性选修课
    assert len(profile["taken_courses_by_module"]["个性选修课"]) == 4
    # Verify required/elective separation exists in missing_courses_by_module
    assert isinstance(profile["missing_courses_by_module"], dict)


def test_personal_analysis_intent_routing_and_verifier_hybrid(db_session):
    import asyncio
    from app.modules.query.understanding import _classify_intent_rule
    from app.modules.retriever.retriever import Candidate
    from app.modules.verifier.verifier import AssertionVerifier

    for q in (
        "我的个性选修学过的课都有哪些",
        "我还可以修读的个性选修课程有哪些",
        "我还能选哪些专业选修课",
        "我个性选修课还差几个学分",
        "我的通识教育课程还需修读哪个类别的",
        "通识五个模块我还差哪几个",
        "我大二上了哪些课",
        "哪些课拉低了我的绩点",
        "我的绩点是多少",
        "我挂了哪几门课",
        "对照培养方案我还有哪些必修课没修",
        "分析一下我的成绩和挂科情况",
        "帮我分析我的学分和绩点",
        "我剩下的可选课程还有哪些",
    ):
        assert _classify_intent_rule(q) == "credit", f"Expected credit for: {q}"

    for oos in (
        "我这样能毕业吗？",
        "帮我排一下大二下学期的选课课表",
        "数据结构这门课推荐选哪位老师给分高？",
        "软件工程毕业该选哪家公司工资最高？",
        "帮我判定一下我的学分达标了吗？",
        "帮我做一份大三保研绩点排名预测和选课规划",
    ):
        assert _classify_intent_rule(oos) == "out_of_scope", f"Expected out_of_scope for: {oos}"

    # Verifier allows expected_credit_numbers + context_candidates (even beyond top-3 citations), refuses fabricated credit
    v = AssertionVerifier()
    cand_top1 = Candidate(
        chunk_id=1,
        block_id=1,
        doc_code="SE-2020",
        doc_title="软件工程2020",
        major="软件工程",
        grade=2020,
        chunk_type="table_row",
        text="模块：国学经典与中华文化；选修要求：选修2学分。",
        structured_json={"模块": "国学经典与中华文化", "选修要求": "选修2学分"},
        page_no=20,
        row_no=1,
        table_no=1,
        course_code=None,
        module_code="通识教育课",
        has_inherited=0,
        is_subtotal=0,
        path="5.2 通识教育课程",
        heading="5.2 通识教育课程",
        char_start=None,
        char_end=None,
    )
    cand_ctx5 = Candidate(
        chunk_id=5,
        block_id=1,
        doc_code="SE-2020",
        doc_title="软件工程2020",
        major="软件工程",
        grade=2020,
        chunk_type="table_row",
        text="模块：生态环境与生命关怀；选修要求：选修2学分。",
        structured_json={"模块": "生态环境与生命关怀", "选修要求": "选修2学分"},
        page_no=20,
        row_no=4,
        table_no=1,
        course_code=None,
        module_code="通识教育课",
        has_inherited=0,
        is_subtotal=0,
        path="5.2 通识教育课程",
        heading="5.2 通识教育课程",
        char_start=None,
        char_end=None,
    )

    async def _chk():
        # Empty cited_candidates, yet 2学分 is present in context_candidates -> pass
        ok_res = await v.verify(
            db_session,
            "已修6.0学分，生态环境与生命关怀要求2学分[5]。",
            [],
            major="软件工程",
            grade=2020,
            expected_credit_numbers=[6.0, 10.0, 4.0],
            context_candidates=[cand_top1, cand_ctx5],
        )
        assert ok_res.action == "pass"

        bad_res = await v.verify(
            db_session,
            "你已修88.5学分[1]。",
            [(1, cand_top1)],
            major="软件工程",
            grade=2020,
            expected_credit_numbers=[6.0, 10.0, 4.0],
            context_candidates=[cand_top1, cand_ctx5],
        )
        assert bad_res.action == "refuse"

    asyncio.run(_chk())


def test_real_db_gen_ed_analysis_if_present():
    from app.core.config import REPO_ROOT
    from app.db.session import create_sqlite_engine
    from sqlalchemy.orm import sessionmaker

    real_db = REPO_ROOT / "backend" / "data" / "curriculum.db"
    if not real_db.is_file():
        return
    eng = create_sqlite_engine(real_db)
    sess = sessionmaker(bind=eng)()
    try:
        agg = CreditAggregator()
        profile = agg.build_chat_profile(
            sess,
            "uid_1",
            grade=2020,
            major="软件工程",
            question="我的通识教育课程还需修读哪个类别的",
        )
        ge = profile["gen_ed_analysis"]
        assert ge["division"] == "理工学部"
        missing_names = {c["category"] for c in ge["missing_required_categories"]}
        assert missing_names == {"国学经典与中华文化", "审美鉴赏与博雅技艺"}
        assert "生态环境与生命关怀" not in missing_names
        ep = ge["elective_pool_status"]
        assert ep is not None and ep["required_credit"] == 4.0
        assert ep["earned_credit"] == 4.0 and ep["gap"] == 0.0
        passed_elec_names = {c["category"] for c in ep["passed_elective_categories"]}
        assert {"文明对话与世界视野", "科学探索与技术创新"} == passed_elec_names
        assert any("家具设计与赏析" == f["course_name"] for f in ge["failed_categories"])

        # Verify humanities/social science 2020 division mandatory modules
        news_profile = agg.build_chat_profile(
            sess,
            "_nonexistent_news_check",
            grade=2020,
            major="新闻学",
            question="通识教育必选哪些类别？",
        )
        news_ge = news_profile["gen_ed_analysis"]
        assert news_ge["division"] == "人文社科学部"
        assert {c["category"] for c in news_ge["missing_required_categories"]} == {
            "国学经典与中华文化",
            "数据科学与人工智能",
            "科学探索与技术创新",
        }
    finally:
        sess.close()
        eng.dispose()


def test_markdown_formatted_answer_verification_and_metrics(db_session):
    import asyncio
    import sys
    from app.core.config import REPO_ROOT
    from app.modules.retriever.retriever import Candidate
    from app.modules.verifier.verifier import AssertionVerifier

    eval_scripts = str(REPO_ROOT / "eval" / "scripts")
    if eval_scripts not in sys.path:
        sys.path.insert(0, eval_scripts)
    from metrics import compute_uncited_assertion_rate

    md_answer = (
        "> **核心结论**：仍需补修 ==国学经典与中华文化== 与 ==审美鉴赏与博雅技艺==（各 **2.0**学分）[1]。\n\n"
        "### 通识模块对照\n"
        "| 模块 | 要求 | 状态 |\n"
        "|---|---|---|\n"
        "| 国学经典与中华文化 | **2.0学分** | 未通过[1] |\n\n"
        "> 本结果由系统按课程编号与教务课程性质归集计算，不构成毕业资格认定，最终以教务审核为准。"
    )
    v = AssertionVerifier()
    cand = Candidate(
        chunk_id=1,
        block_id=1,
        doc_code="SE-2020",
        doc_title="软件工程2020",
        major="软件工程",
        grade=2020,
        chunk_type="table_row",
        text="模块：国学经典与中华文化；选修要求：选修2学分。",
        structured_json={"模块": "国学经典与中华文化", "选修要求": "选修2学分"},
        page_no=20,
        row_no=1,
        table_no=1,
        course_code=None,
        module_code="通识教育课",
        has_inherited=0,
        is_subtotal=0,
        path="5.2 通识教育课程",
        heading="5.2 通识教育课程",
        char_start=None,
        char_end=None,
    )
    res = asyncio.run(
        v.verify(
            db_session,
            md_answer,
            [(1, cand)],
            major="软件工程",
            grade=2020,
            expected_credit_numbers=[6.0, 10.0, 4.0],
            context_candidates=[cand],
        )
    )
    assert res.action == "pass"
    # Table separator / heading / disclaimer skipped; cited core lines counted as cited
    rate = compute_uncited_assertion_rate(md_answer)
    assert rate == 0.0


def test_retake_makeup_cross_module_and_gpa_ranking():
    from app.core.config import REPO_ROOT
    from app.db.session import create_sqlite_engine
    from sqlalchemy.orm import sessionmaker

    real_db = REPO_ROOT / "backend" / "data" / "curriculum.db"
    if not real_db.is_file():
        return
    eng = create_sqlite_engine(real_db)
    sess = sessionmaker(bind=eng)()
    try:
        agg = CreditAggregator()
        raw_txt = (REPO_ROOT / "docs" / "测试成绩单.txt").read_text(encoding="utf-8")
        parsed = parse_paste_transcript(html=None, text=raw_txt)
        patch4 = (
            "20\n2023-2024春季学期\n620GT002\n体育（2）\n体育学院\n84\n1\n32\n3.3\n其它\n正常考试\n必修\n公共基础课程/\n"
            "40\n2024-2025秋季学期\n800ZP007\n离散数学\n软件学院\n62\n4\n64\n1.7\n考试\n正常考试\n必修\n专业类平台课\n"
            "60\n2025-2026秋季学期\n800ZX002\n软件界面艺术设计与实践\n软件学院\n80\n2\n39\n3\n考查\n正常考试\n选修\n个性/专业选修课\n"
            "65\n2026-2027夏季学期\n800ZH008\n毕业实习\n软件学院\n85\n4\n4\n3.7\n考查\n正常考试\n必修\n专业核心课"
        )
        merged = parse_paste_transcript(
            html=None, text=patch4, existing_rows=parsed.parsed_rows
        )
        assert len(merged.parsed_rows) == 65
        assert merged.incomplete_rows == []

        test_hash = "__unit_test_retake_cross__"
        try:
            agg.import_transcript(
                sess,
                student_hash=test_hash,
                major="软件工程",
                grade=2020,
                rows=merged.parsed_rows,
            )
            summary = agg.summarize(sess, test_hash, grade=2020, major="软件工程")
            assert summary.reconciliation.passed is True
            assert summary.reconciliation.raw_total_credit == 140.5
            assert summary.reconciliation.earned_credit == 131.0
            assert summary.total_required == 157.5
            assert summary.total_module_gap == 27.5
            assert summary.total_net_diff == 26.5
            assert "不可跨模块抵扣" in summary.total_gap_note
            assert summary.gpa_summary is not None
            assert summary.gpa_summary.retake_passed_count == 4
            assert len(summary.retake_makeup_courses) == 5
            rm_names = {c["course_name"] for c in summary.retake_makeup_courses}
            assert rm_names == {
                "大学物理（1）上",
                "高等数学（1）下",
                "英语词汇学",
                "概率论与数理统计（1）",
                "计算机系统基础",
            }
            assert summary.gpa_summary.best_semester is not None
            assert summary.gpa_summary.worst_semester is not None
            assert "P/通过制" in summary.gpa_summary.gpa_credits_note

            profile = agg.build_chat_profile(
                sess,
                test_hash,
                grade=2020,
                major="软件工程",
                question="专业平台课为什么差5.5学分？还有哪些重修课程？",
            )
            assert profile["total_required"] == 157.5
            assert profile["total_module_gap"] == 27.5
            # Cross-module same-name course 800ZP013 vs 800ZH021 信息管理概论 explains the 2.0 credit gap
            plat_missing = profile["missing_courses_by_module"]["专业平台课"]
            cm_list = plat_missing.get("cross_module_matched", [])
            assert any(
                x["plan_code"] == "800ZP013" and x["taken_code"] == "800ZH021"
                for x in cm_list
            )
            # Out-of-plan course 800ZP025 计算机系统基础 surfaced cleanly
            assert any(c["code"] == "800ZP025" for c in profile["out_of_plan_courses"])
            # No None in chat by_semester; ranked descending strictly
            ranked = profile["gpa_summary"]["by_semester_ranked_by_gpa"]
            numeric_gpas = [
                s["weighted_gpa"] for s in ranked if isinstance(s["weighted_gpa"], (int, float))
            ]
            assert numeric_gpas == sorted(numeric_gpas, reverse=True)
            assert all(s["weighted_gpa"] is not None for s in profile["gpa_summary"]["by_semester"])
        finally:
            agg.clear_transcript(sess, student_hash=test_hash, major="软件工程")
    finally:
        sess.close()
        eng.dispose()
