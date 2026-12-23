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
