"""端到端冒烟测试：seed → 问答闭环（无 API Key 降级模式）。"""
from __future__ import annotations

import pytest


@pytest.fixture(scope="module")
def seeded_db(tmp_path_factory):
    from app.db.models import init_engine
    from app.core.config import get_settings
    from app.core.ingest import ingest_file
    from app.seed.seed_data import DEMO_DOC, build_demo_docx

    db = tmp_path_factory.mktemp("db") / "test.db"
    init_engine(str(db))
    tmp = tmp_path_factory.mktemp("raw") / "demo.docx"
    path = build_demo_docx(str(tmp))
    from app.db.models import get_session

    s = get_session()
    ingest_file(s, path, DEMO_DOC["doc_code"], DEMO_DOC["title"],
                DEMO_DOC["major"], DEMO_DOC["grade"], DEMO_DOC["doc_type"])
    yield s
    s.close()


def test_health_and_document_count(seeded_db):
    from app.db.models import Document

    assert seeded_db.query(Document).count() == 1


def test_factual_question_answered(seeded_db):
    from app.core.pipeline import QAPipeline

    p = QAPipeline(seeded_db)
    r = p.answer("数据结构与算法这门课几学分？", grade=2023)
    assert r.status == "answered"
    assert r.citations, "应有引用卡片"
    # 课程号实体应被覆盖
    assert any(c.get("is_subtotal") is False for c in r.citations)


def test_out_of_scope_refused(seeded_db):
    from app.core.pipeline import QAPipeline

    p = QAPipeline(seeded_db)
    r = p.answer("帮我排一下大二的课表", grade=2023)
    assert r.status == "refused"
    assert r.refusal_code == "R_OUT_OF_SCOPE"


def test_version_missing_refused(seeded_db):
    from app.core.pipeline import QAPipeline

    p = QAPipeline(seeded_db)
    r = p.answer("2022 级培养方案要求是什么？", grade=2022)
    assert r.status == "refused"
    assert r.refusal_code == "R_VERSION_MISSING"
