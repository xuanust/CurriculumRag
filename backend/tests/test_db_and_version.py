"""Tests for 14-table DDL, SQLite PRAGMAs, FK cascade, enrollment_ym mapping, and major isolation."""
from __future__ import annotations

from sqlalchemy import inspect, text

from app.core.config import now_iso
from app.db.models import Block, Chunk, Course, Document
from app.db.session import get_engine
from app.modules.version.resolver import VersionResolver
from tests.conftest import seed_minimal_plans


def test_all_14_tables_and_pragmas(db_session):
    engine = get_engine()
    tables = set(inspect(engine).get_table_names())
    expected = {
        "documents",
        "blocks",
        "chunks",
        "parse_issues",
        "modules",
        "curriculum_baseline",
        "courses",
        "course_aliases",
        "student_transcript",
        "sessions",
        "messages",
        "eval_cases",
        "eval_runs",
        "audit_log",
    }
    assert expected.issubset(tables)
    fk_on = db_session.execute(text("PRAGMA foreign_keys")).scalar()
    jmode = db_session.execute(text("PRAGMA journal_mode")).scalar()
    assert fk_on == 1
    assert str(jmode).lower() == "wal"


def test_fk_cascade_delete_document(db_session):
    d20, _ = seed_minimal_plans(db_session)
    assert db_session.query(Block).filter(Block.document_id == d20.id).count() == 1
    assert db_session.query(Chunk).filter(Chunk.document_id == d20.id).count() == 1

    db_session.delete(d20)
    db_session.commit()
    assert db_session.query(Block).filter(Block.document_id == d20.id).count() == 0
    assert db_session.query(Chunk).filter(Chunk.document_id == d20.id).count() == 0


def test_enrollment_ym_mapping_and_major_isolation(db_session):
    seed_minimal_plans(db_session)
    # Also seed a second major (网络空间安全) 2024 plan to prove isolation
    ts = now_iso()
    db_session.add(
        Document(
            doc_code="CYBER-2024-PLAN-v1",
            title="网络空间安全专业培养方案（2024版）",
            major="网络空间安全",
            grade=2024,
            effective_from_ym="2024-09",
            doc_type="plan",
            version_tag="v1",
            revision_status="final",
            file_path="docs/软件学院2024培养方案.pdf",
            file_sha256="sha-cyber",
            parse_status="online",
            is_answerable=1,
            uploaded_at=ts,
        )
    )
    db_session.add(
        Course(
            course_code="800ZH010",
            course_name_std="现代密码学",
            credit=3.5,
            module_code="专业核心课",
            major="网络空间安全",
            grade=2024,
        )
    )
    db_session.commit()

    vr = VersionResolver()
    # 2020-08 -> missing/refuse
    r_old = vr.resolve(db_session, major="软件工程", enrollment_ym="2020-08")
    assert r_old.grade is None and r_old.missing_reason is not None

    # 2020-09..2024-08 (including 2023-09!) -> 2020
    for ym in ("2020-09", "2022-09", "2023-09", "2024-08"):
        r = vr.resolve(db_session, major="软件工程", enrollment_ym=ym)
        assert r.grade == 2020, f"Expected 2020 for {ym}, got {r.grade}"
        assert r.missing_reason is None

    # 2024-09 -> 2024
    for ym in ("2024-09", "2025-09"):
        r = vr.resolve(db_session, major="软件工程", enrollment_ym=ym)
        assert r.grade == 2024

    # Cross-version comparison detection
    r_cmp = vr.resolve(
        db_session,
        major="软件工程",
        question="2020和2024版培养方案的数据结构学分有什么区别？",
    )
    assert r_cmp.is_compare is True
    assert r_cmp.compare_grades == [2020, 2024]

    # Major isolation on available_versions
    se_vers = [v["grade"] for v in vr.available_versions(db_session, "软件工程")]
    cy_vers = [v["grade"] for v in vr.available_versions(db_session, "网络空间安全")]
    assert se_vers == [2020, 2024]
    assert cy_vers == [2024]
