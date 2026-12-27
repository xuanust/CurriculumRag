"""Regression coverage for the API, index partitions and task scheduler."""
import asyncio
from io import BytesIO

import numpy as np
import pytest
from openpyxl import Workbook
from sqlalchemy import event

from app.api.deps import get_registry
from app.core.errors import AppError
from app.db.models import Chunk, CurriculumBaseline
from app.modules.credit.file_parser import parse_transcript_file
from app.modules.eval.evidence import resolve_evidence
from tests.conftest import FakeEmbedProvider, FakeLLMProvider, FakeRerankProvider, seed_minimal_plans


def test_credit_invalid_inputs_preserve_saved_rows(client, user_headers):
    url = "/api/credit/analyze"
    csv = "课程名称,学分,成绩\n数据结构,4,85".encode("gb18030")
    res = client.post(url, headers=user_headers, files={"file": ("a.csv", csv)})
    assert res.status_code == 200, res.text
    for data in (
        {"json": {"rows": [{"course_name": "A", "credit": -1}]}},
        {"json": {"rows": [{"course_name": "A", "credit": "NaN"}]}},
        {"content": "{"},
        {"files": {"file": ("a.xlsx", b"broken")}},
        {"files": {"file": ("a.csv", csv)}, "data": {"grade": "bad"}},
        {"files": {"file": ("a.csv", csv)}, "data": {"manual_overrides": "[]"}},
        {"files": {"file": ("a.csv", "课程名称,学分\n课程,缺失".encode())}},
    ):
        response = client.post(url, headers=user_headers, **data)
        assert response.status_code == 422, response.text
        assert "error" in response.json()
    saved = client.get("/api/credit/latest", headers=user_headers).json()
    assert [row["course_name"] for row in saved["rows"]] == ["数据结构"]


def test_excel_preserves_zero():
    book = Workbook()
    book.active.append(["课程名称", "学分", "成绩"])
    book.active.append(["测试课", 0, 0])
    stream = BytesIO()
    book.save(stream)
    row, = parse_transcript_file("a.xlsx", stream.getvalue())
    assert row.credit == row.score_num == 0


def test_baseline_batch_is_atomic(client, db_session, super_admin_headers):
    url = "/api/admin/baselines/import"
    item = dict(grade=2024, module_code="A", module_name="基础", required_credit=4,
                source_doc_code="SE", evidence_text="原文")
    bad = dict(item, module_code="B", evidence_text=" ")
    res = client.post(url, headers=super_admin_headers, json={"items": [item, bad]})
    assert res.status_code == 422
    assert db_session.query(CurriculumBaseline).count() == 0
    res = client.post(url, headers=super_admin_headers, json={"items": [item]})
    assert res.json() == {"imported": 1}
    res = client.post(url, headers=super_admin_headers, files={"file": ("a.yaml", b"[")})
    assert res.status_code == 422


def test_scoped_rebuild_and_immediate_conflict(db_session):
    first, second = seed_minimal_plans(db_session)
    admin = get_registry().admin
    admin.embed = FakeEmbedProvider()

    async def run():
        with pytest.raises(AppError) as err:
            await admin.trigger_rebuild_task(db_session, doc_codes=["unknown"], force=True)
        assert err.value.status_code == 404
        empty = await admin.embed_pending_chunks(db_session, doc_ids=[], force=True)
        assert empty["embedded"] == 0
        task = await admin.trigger_rebuild_task(db_session, doc_codes=[first.doc_code], force=True)
        with pytest.raises(AppError) as err:
            await admin.trigger_parse_task(db_session, second.id)
        assert err.value.status_code == 409
        await admin._active_task
        result = admin.get_task(task["task_id"])
        assert result.status == "succeeded", result.error
        assert result.result["embed"]["embedded"] == 1

    asyncio.run(run())


def test_invalid_blob_keeps_sparse_without_reloading_terms(db_session, monkeypatch):
    seed_minimal_plans(db_session)
    db_session.query(Chunk).filter_by(grade=2024).update({"embedding": b"x"})
    db_session.commit()
    reg = get_registry()
    part = reg.index_manager.get_partition(db_session, "软件工程", 2024)
    assert part.bm25 is not None and part.matrix is None
    monkeypatch.setattr("jieba.add_word", lambda *args, **kwargs: pytest.fail("重复注册词典"))
    reg.index_manager.search_sparse(db_session, part, "数据结构")
    assert reg.index_manager.search_dense(part, np.ones(8)) == []


def test_session_list_query_count(client, db_session, user_headers):
    invalid = client.post("/api/chat/query", headers=user_headers,
                          json={"question": "学分", "options": {"top_k": "sensitive-value"}})
    assert invalid.status_code == 422
    assert "sensitive-value" not in invalid.text
    assert "options.top_k" in invalid.json()["error"]["message"]
    for _ in range(3):
        assert client.post("/api/chat/sessions", json={}, headers=user_headers).status_code == 200
    queries = []
    engine = db_session.get_bind()

    def collect(conn, cursor, statement, parameters, context, executemany):
        if "FROM sessions" in statement or "FROM messages" in statement:
            queries.append(statement)

    event.listen(engine, "before_cursor_execute", collect)
    try:
        res = client.get("/api/chat/sessions", headers=user_headers)
        assert len(res.json()) == 3
        assert len(queries) == 1
    finally:
        event.remove(engine, "before_cursor_execute", collect)
    res = client.post("/api/chat/query", headers=user_headers,
                      json={"question": "学分", "session_key": "missing"})
    assert res.status_code == 404


def test_compare_checks_each_version_before_streaming(client, db_session, user_headers):
    seed_minimal_plans(db_session)
    pipeline = get_registry().pipeline
    llm = FakeLLMProvider("数据结构为4.0学分[1]。")
    pipeline.query_understanding.llm = pipeline.generator.llm = pipeline.verifier.llm = llm
    pipeline.retriever.embed_provider = FakeEmbedProvider()
    pipeline.reranker.provider = FakeRerankProvider(score=0.9)
    session = client.post("/api/chat/sessions", headers=user_headers, json={}).json()
    key = session["session_key"]
    response = client.post(
        "/api/chat/query", headers=user_headers,
        json={"session_key": key, "question": "2020和2024版培养方案的数据结构学分有什么区别？"},
    )
    assert response.status_code == 200
    messages = client.get(f"/api/chat/sessions/{key}", headers=user_headers).json()["messages"]
    answer = messages[-1]
    assert answer["status"] == "degraded", answer
    assert [v["action"] for v in answer["verify"]["versions"]] == ["refuse", "pass"]
    assert response.text.count(llm.reply) == 1

    llm.fail = True
    evidence = client.post(
        "/api/chat/query", headers=user_headers,
        json={"question": "2020和2024版培养方案的数据结构学分有什么区别？",
              "options": {"include_evidence_only": True}},
    )
    assert "生成失败" not in evidence.text
    assert evidence.text.count('"version_group"') == 2


def test_import_rollback_on_summary_failure(client, user_headers, monkeypatch):
    url = "/api/credit/analyze"
    original = {"rows": [{"course_name": "原课程", "credit": 1}]}
    assert client.post(url, headers=user_headers, json=original).status_code == 200

    def fail_summary(*args, **kwargs):
        raise AppError("SUMMARY_ERROR", "模拟汇总失败", 422)

    with monkeypatch.context() as patch:
        patch.setattr(get_registry().credit, "summarize", fail_summary)
        response = client.post(url, headers=user_headers,
                               json={"rows": [{"course_name": "新课程", "credit": 4}]})
        assert response.status_code == 422
    result = client.get("/api/credit/latest", headers=user_headers).json()
    assert [r["course_name"] for r in result["rows"]] == ["原课程"]


def test_doc_registration_and_metadata(client, super_admin_headers):
    url = "/api/admin/documents"
    files = {"file": ("a.pdf", b"%PDF-1.4")}
    for code, expected in [("bad/name", 422), ("TEST-2024", 200)]:
        res = client.post(url, headers=super_admin_headers, files=files,
                          data={"grade": "2024", "doc_code": code})
        assert res.status_code == expected, res.text


def test_frozen_evidence_ids_are_not_database_keys(db_session):
    seed_minimal_plans(db_session)
    chunk = db_session.query(Chunk).filter_by(grade=2020).one()
    span = {k: getattr(chunk, k) for k in
            ("major", "grade", "doc_code", "page_no", "row_no", "chunk_type")}
    span["chunk_id"] = 9999
    case = {"case_uid": "test", "gold_chunk_ids": [9999], "gold_spans_json": [span]}
    assert resolve_evidence(db_session, [case]) == []
    assert case["gold_chunk_ids"] == [chunk.id]
    assert span["chunk_id"] == chunk.id
    span["page_no"] = -1
    assert resolve_evidence(db_session, [case])


def test_compare_total_refusal_emits_refusal_event(client, db_session, user_headers):
    import json

    seed_minimal_plans(db_session)
    pipeline = get_registry().pipeline
    llm = FakeLLMProvider("数据结构为4.0学分[1]。")
    pipeline.query_understanding.llm = pipeline.generator.llm = pipeline.verifier.llm = llm
    pipeline.retriever.embed_provider = FakeEmbedProvider()
    pipeline.reranker.provider = FakeRerankProvider(score=0.9)

    session = client.post("/api/chat/sessions", headers=user_headers, json={}).json()
    key = session["session_key"]
    response = client.post(
        "/api/chat/query",
        headers=user_headers,
        json={"session_key": key, "question": "对比2018版和2019版软件工程的数据结构学分"},
    )
    assert response.status_code == 200

    events = []
    for block in response.text.strip().split("\n\n"):
        ev_name = ""
        ev_data = {}
        for line in block.splitlines():
            if line.startswith("event:"):
                ev_name = line[6:].strip()
            elif line.startswith("data:"):
                ev_data = json.loads(line[5:].strip())
        if ev_name:
            events.append((ev_name, ev_data))

    refusals = [data for name, data in events if name == "refusal"]
    assert len(refusals) == 1, events
    assert refusals[0]["code"]
    assert refusals[0]["message"]

    messages = client.get(f"/api/chat/sessions/{key}", headers=user_headers).json()["messages"]
    answer = messages[-1]
    assert answer["status"] == "refused", answer
    assert answer["refusal_code"]


def test_index_status_reports_bm25_cached(client, db_session, super_admin_headers):
    seed_minimal_plans(db_session)
    get_registry().index_manager.get_partition(db_session, "软件工程", 2024)
    res = client.get("/api/admin/index/status", headers=super_admin_headers)
    assert res.status_code == 200, res.text
    partitions = res.json()["partitions"]
    target = next(p for p in partitions if p["major"] == "软件工程" and p["grade"] == 2024)
    assert target["bm25_cached"] is True


def test_manual_override_matches_integer_credit_key(client, db_session, user_headers):
    res = client.post(
        "/api/credit/analyze",
        headers=user_headers,
        json={
            "rows": [
                {
                    "course_code": "",
                    "course_name": "校际交流拓展专题课",
                    "credit": 2.0,
                    "score_raw": "91",
                    "score_num": 91,
                }
            ],
            "manual_overrides": {"校际交流拓展专题课|2": "通识教育课"},
        },
    )
    assert res.status_code == 200, res.text
    data = res.json()
    assert data["unmatched"] == []
    assert data["total_earned"] == 2.0
    gen_ed = next(m for m in data["modules"] if m["module_code"] == "通识教育课")
    assert gen_ed["earned_credit"] == 2.0


def test_gpa_is_none_not_zero_when_grade_points_missing(client, db_session, user_headers):
    res = client.post(
        "/api/credit/analyze",
        headers=user_headers,
        json={
            "rows": [
                {
                    "course_code": "800ZP001",
                    "course_name": "程序设计基础",
                    "credit": 4.0,
                    "score_raw": "88",
                    "score_num": 88,
                },
                {
                    "course_code": "800ZP026",
                    "course_name": "操作系统",
                    "credit": 3.5,
                    "score_raw": "48",
                    "score_num": 48,
                },
            ]
        },
    )
    assert res.status_code == 200, res.text
    gpa = res.json()["gpa_summary"]
    assert gpa["weighted_gpa"] is None
    assert gpa["weighted_avg_score"] is not None
