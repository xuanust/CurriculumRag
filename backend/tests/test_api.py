"""API contract tests for all 19 v1.2 endpoints, SSE ordering, auth, lock 409, and /api/health."""
from __future__ import annotations

import asyncio
import json

from app.api.deps import get_registry
from app.core.config import now_iso
from app.db.models import Chunk, EvalCase
from app.db.session import get_session_factory
from tests.conftest import (
    FakeEmbedProvider,
    FakeLLMProvider,
    FakeRerankProvider,
    seed_minimal_plans,
)


def _parse_sse(raw: str) -> list[tuple[str, dict]]:
    events = []
    for block in raw.strip().split("\n\n"):
        ev_name = ""
        data = {}
        for ln in block.splitlines():
            if ln.startswith("event:"):
                ev_name = ln[6:].strip()
            elif ln.startswith("data:"):
                data = json.loads(ln[5:].strip())
        if ev_name:
            events.append((ev_name, data))
    return events


def test_legacy_routes_removed_and_health_is_local_only(
    client, db_session, user_headers, monkeypatch
):
    seed_minimal_plans(db_session)

    # Windows-originated absolute PDF path should resolve via cross-platform basename fallback
    from app.api.routes_admin import _resolve_doc_file

    resolved_pdf = _resolve_doc_file(r"E:\CurriculumRag\docs\软件学院2020培养方案.pdf")
    assert resolved_pdf is not None and resolved_pdf.is_file()

    # Confirm legacy MVP routes do not exist
    assert client.post("/api/chat", json={"question": "hi"}).status_code == 404
    assert client.post("/api/admin/ingest").status_code == 404
    assert client.post("/api/credit/scrape").status_code == 404

    # /api/health must NEVER make external HTTP requests and stays public
    import httpx

    def _forbid_http(*_a, **_kw):
        raise AssertionError("/api/health must not make external HTTP calls")

    monkeypatch.setattr(httpx.AsyncClient, "get", _forbid_http)
    monkeypatch.setattr(httpx.AsyncClient, "post", _forbid_http)

    r = client.get("/api/health")
    assert r.status_code == 200
    body = r.json()
    assert body["status"] == "ok"
    assert body["db"] == "ok"
    assert body["documents_online"] == 2

    # /api/health/deps requires admin JWT
    assert client.get("/api/health/deps").status_code == 401
    assert client.get("/api/health/deps", headers=user_headers).status_code == 403


def test_admin_auth_and_write_gate(client, user_headers, super_admin_headers):
    assert client.get("/api/admin/documents").status_code == 401
    assert (
        client.get(
            "/api/admin/documents",
            headers={"Authorization": "Bearer wrong-token"},
        ).status_code
        == 401
    )
    assert client.get("/api/admin/documents", headers=user_headers).status_code == 403
    ok = client.get("/api/admin/documents", headers=super_admin_headers)
    assert ok.status_code == 200


def test_chat_session_sse_and_no_silent_echo_on_llm_error(
    client, db_session, user_headers
):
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

    # Unauthenticated access rejected
    assert (
        client.post(
            "/api/chat/sessions",
            json={"major": "软件工程", "enrollment_ym": "2023-09"},
        ).status_code
        == 401
    )

    # Create session with 2023-09 enrollment_ym -> maps to 2020 plan
    s_resp = client.post(
        "/api/chat/sessions",
        headers=user_headers,
        json={"major": "软件工程", "enrollment_ym": "2023-09"},
    )
    assert s_resp.status_code == 200
    s_data = s_resp.json()
    assert s_data["grade"] == 2020
    assert s_data["available_grades"] == [2020, 2024]

    # Pre-2020-09 enrollment_ym refused cleanly
    s_bad = client.post(
        "/api/chat/sessions",
        headers=user_headers,
        json={"major": "软件工程", "enrollment_ym": "2020-08"},
    )
    assert s_bad.status_code == 422

    # Streamed query on 2024 plan
    q_resp = client.post(
        "/api/chat/query",
        headers=user_headers,
        json={
            "question": "数据结构几学分？",
            "major": "软件工程",
            "enrollment_ym": "2024-09",
            "options": {"debug": True},
        },
    )
    assert q_resp.status_code == 200
    evs = _parse_sse(q_resp.text)
    names = [e[0] for e in evs]
    assert names[0] == "meta"
    assert "delta" in names
    assert "verify" in names
    assert "citations" in names
    assert names[-1] == "done"
    assert evs[-1][1]["status"] == "answered"

    # Empty rewrite content from LLM must never crash with IndexError
    reg.pipeline.llm = FakeLLMProvider("")
    reg.pipeline.query_understanding.llm = reg.pipeline.llm
    q_empty_rewrite = client.post(
        "/api/chat/query",
        headers=user_headers,
        json={
            "session_key": s_data["session_key"],
            "question": "《量子计算导论》这门课几学分？",
            "major": "软件工程",
            "grade": 2024,
        },
    )
    evs_unk = _parse_sse(q_empty_rewrite.text)
    assert any(n == "refusal" and d["code"] == "R_ENTITY_UNCOVERED" for n, d in evs_unk)

    # Simulate LLM failure -> MUST NOT silently echo as answered
    fail_llm = FakeLLMProvider(fail=True)
    reg.pipeline.llm = fail_llm
    reg.pipeline.query_understanding.llm = fail_llm
    reg.pipeline.generator.llm = fail_llm
    q_fail = client.post(
        "/api/chat/query",
        headers=user_headers,
        json={"question": "数据结构几学分？", "major": "软件工程", "grade": 2024},
    )
    evs_fail = _parse_sse(q_fail.text)
    assert any(n == "refusal" and d["code"] == "R_GENERATE_FAILED" for n, d in evs_fail)
    assert evs_fail[-1][1]["status"] == "degraded"
    assert "llm_failed" in evs_fail[-1][1]["degraded"]


def test_admin_table_edit_incremental_and_lock_conflict(
    client, db_session, super_admin_headers
):
    _, d24 = seed_minimal_plans(db_session)
    reg = get_registry()
    reg.admin.embed = FakeEmbedProvider()
    headers = super_admin_headers

    # Check document detail
    detail = client.get(f"/api/admin/documents/{d24.id}?view=blocks", headers=headers)
    assert detail.status_code == 200
    blk_id = detail.json()["items"][0]["block_id"]

    # First save: row 1 unchanged? New structure with 2 rows -> reembedded=2
    r1 = client.put(
        f"/api/admin/blocks/{blk_id}/table",
        headers=headers,
        json={
            "header": [
                {"col": 0, "name": "课程编码"},
                {"col": 1, "name": "课程名称"},
                {"col": 2, "name": "学分"},
            ],
            "rows": [
                {
                    "row_no": 1,
                    "is_subtotal": False,
                    "module_code": "专业基础课",
                    "cells": {"课程编码": "800ZP023", "课程名称": "数据结构", "学分": "4.0"},
                },
                {
                    "row_no": 2,
                    "is_subtotal": False,
                    "module_code": "专业基础课",
                    "cells": {"课程编码": "800ZP026", "课程名称": "操作系统", "学分": "3.5"},
                },
            ],
            "footnotes": [],
            "resolve_issue_ids": [],
        },
    )
    assert r1.status_code == 200
    assert r1.json()["rechunked"] == 3  # table_header + 2 table_row

    # Second save changing only row 2 -> row 1 + header skipped_cached, only row 2 reembedded!
    r2 = client.put(
        f"/api/admin/blocks/{blk_id}/table",
        headers=headers,
        json={
            "header": [
                {"col": 0, "name": "课程编码"},
                {"col": 1, "name": "课程名称"},
                {"col": 2, "name": "学分"},
            ],
            "rows": [
                {
                    "row_no": 1,
                    "is_subtotal": False,
                    "module_code": "专业基础课",
                    "cells": {"课程编码": "800ZP023", "课程名称": "数据结构", "学分": "4.0"},
                },
                {
                    "row_no": 2,
                    "is_subtotal": False,
                    "module_code": "专业基础课",
                    "cells": {"课程编码": "800ZP026", "课程名称": "操作系统", "学分": "4.0"},
                },
            ],
            "footnotes": [],
            "resolve_issue_ids": [],
        },
    )
    assert r2.status_code == 200
    assert r2.json()["skipped_cached"] == 2
    assert r2.json()["reembedded"] == 1

    # Verify lock conflict returns 409
    async def _acquire_and_check():
        await reg.admin._op_lock.acquire()

    asyncio.run(_acquire_and_check())
    try:
        r_409 = client.post(f"/api/admin/documents/{d24.id}/parse", headers=headers)
        assert r_409.status_code == 409
    finally:
        reg.admin._op_lock.release()


def test_eval_run_and_report_sanitized(client, db_session, super_admin_headers):
    seed_minimal_plans(db_session)
    db_session.add(
        EvalCase(
            case_uid="O-001",
            question="帮我排一下大二的选课课表",
            question_type="out_of_scope",
            major="软件工程",
            grade=2024,
            created_at=now_iso(),
        )
    )
    db_session.commit()

    headers = super_admin_headers
    r = client.post(
        "/api/eval/run",
        headers=headers,
        json={"run_code": "smoke-eval-1"},
    )
    assert r.status_code == 200
    run_id = r.json()["run_id"]
    rep = client.get(f"/api/eval/report/{run_id}", headers=headers)
    assert rep.status_code == 200
    assert rep.json()["overall"]["refusal_accuracy"] == 1.0

    # Helper GET /api/eval/runs
    runs_resp = client.get("/api/eval/runs", headers=headers)
    assert runs_resp.status_code == 200
    runs_body = runs_resp.json()
    assert runs_body["eval_cases_count"] == 1
    assert len(runs_body["items"]) == 1
    assert runs_body["items"][0]["run_code"] == "smoke-eval-1"
    assert runs_body["items"][0]["operator"] == "superadmin"


def test_read_only_helper_endpoints_for_frontend(
    client, db_session, tmp_path, user_headers, super_admin_headers
):
    _, d24 = seed_minimal_plans(db_session)
    # Point d24 file_path to a fake PDF bytes file in tmp_path
    pdf_file = tmp_path / "SE-2024-PLAN-v1.pdf"
    pdf_file.write_bytes(b"%PDF-1.4\n%fake\n")
    d24.file_path = str(pdf_file)
    db_session.commit()

    headers = super_admin_headers
    raw_user_token = user_headers["Authorization"].split(" ", 1)[1]

    # 1. GET /api/documents/{doc_code}/file (unauth 401, Bearer 200, ?token= 200)
    assert client.get("/api/documents/SE-2024-PLAN-v1/file").status_code == 401
    f_resp = client.get("/api/documents/SE-2024-PLAN-v1/file", headers=user_headers)
    assert f_resp.status_code == 200
    assert f_resp.headers["content-type"].startswith("application/pdf")
    assert f_resp.content.startswith(b"%PDF")
    f_q = client.get(f"/api/documents/SE-2024-PLAN-v1/file?token={raw_user_token}")
    assert f_q.status_code == 200
    assert f_q.content.startswith(b"%PDF")
    assert (
        client.get("/api/documents/NON-EXISTENT/file", headers=user_headers).status_code
        == 404
    )

    # 2. GET /api/chunks/{chunk_id}/context (unauth 401, auth 200)
    ch = db_session.query(Chunk).filter(Chunk.document_id == d24.id).first()
    assert ch is not None
    assert client.get(f"/api/chunks/{ch.id}/context").status_code == 401
    c_resp = client.get(f"/api/chunks/{ch.id}/context", headers=user_headers)
    assert c_resp.status_code == 200
    c_data = c_resp.json()
    assert c_data["chunk"]["chunk_id"] == ch.id
    assert c_data["block"]["block_id"] == ch.block_id
    assert c_data["has_pdf"] is True
    assert client.get("/api/chunks/999999/context", headers=user_headers).status_code == 404

    # 3. Enriched GET /api/admin/documents/{id}
    d_resp = client.get(f"/api/admin/documents/{d24.id}?view=full", headers=headers)
    assert d_resp.status_code == 200
    d_data = d_resp.json()
    assert d_data["major"] == "软件工程"
    assert d_data["grade"] == 2024
    assert d_data["has_pdf"] is True
    assert "issues_list" in d_data["items"][0]

    # 4. GET /api/admin/index/status
    idx_resp = client.get("/api/admin/index/status", headers=headers)
    assert idx_resp.status_code == 200
    idx_data = idx_resp.json()
    assert idx_data["chunks_total"] > 0
    assert len(idx_data["partitions"]) >= 1
