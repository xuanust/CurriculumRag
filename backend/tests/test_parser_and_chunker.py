"""Tests for 2020 CMap repair, 2024 major filtering, subtotal marking, and Chunker."""
from __future__ import annotations

from pathlib import Path

from app.core.config import REPO_ROOT
from app.modules.chunker.chunker import Chunker
from app.modules.parser.cmap_repair import repair_text_fallback
from app.modules.parser.college_splitter import discover_plans_in_docs
from app.modules.parser.parser import Parser, extract_courses_from_blocks


def test_cmap_repair_fallback():
    assert repair_text_fallback('5""QP""#') == "800ZH001"
    assert repair_text_fallback("!)’") == "2.5"


def test_real_2020_and_2024_pdfs_parse_and_chunk():
    p20 = REPO_ROOT / "docs" / "软件学院2020培养方案.pdf"
    p24 = REPO_ROOT / "docs" / "软件学院2024培养方案.pdf"
    assert p20.exists() and p24.exists()

    parser = Parser()
    chunker = Chunker()

    res20 = parser.parse_document(p20, "SE-2020-PLAN-v1")
    courses20, conflicts20 = extract_courses_from_blocks(res20.blocks, "软件工程", 2020)
    assert len(conflicts20) == 0
    assert len(courses20) >= 70
    names20 = {c["course_name_std"] for c in courses20}
    assert "思想道德修养与法律基础" in names20
    assert "企业级应用开发" in names20
    assert "现代密码学" not in names20  # Cyber-security core excluded

    chunks20 = chunker.chunk_document(
        res20.blocks, major="软件工程", grade=2020, doc_code="SE-2020-PLAN-v1"
    )
    total_rows_20 = [c for c in chunks20 if "课程体系：总计" in c.text]
    assert total_rows_20 and all(c.is_subtotal == 0 for c in total_rows_20)
    assert any("【" in c.text and "学分：" in c.text for c in chunks20 if c.chunk_type == "table_row")

    res24 = parser.parse_document(p24, "SE-2024-PLAN-v1")
    courses24, conflicts24 = extract_courses_from_blocks(res24.blocks, "软件工程", 2024)
    assert len(conflicts24) == 0
    assert len(courses24) >= 85
    names24 = {c["course_name_std"] for c in courses24}
    assert "思想道德与法治" in names24
    assert "软件开发实训" in names24
    assert "现代密码学" not in names24  # Cyber-security p17-28 excluded

    # Fixed-length ablation baseline
    fixed_chunks = chunker.chunk_document(
        res24.blocks[:3],
        major="软件工程",
        grade=2024,
        doc_code="SE-2024-PLAN-v1",
        strategy="fixed_length",
    )
    assert all(c.chunk_type == "prose" for c in fixed_chunks)


def test_universal_cff_cmap_repair_and_college_splitter():
    docs_dir = REPO_ROOT / "docs"
    specs = discover_plans_in_docs(docs_dir, write_missing_rules=False)
    codes = {s["doc_code"] for s in specs}
    assert len(specs) == 12
    for expected in (
        "SE-2020-PLAN-v1",
        "SE-2024-PLAN-v1",
        "CYBER-2020-PLAN-v1",
        "CYBER-2024-PLAN-v1",
        "JOUR-2020-PLAN-v1",
        "RTV-2020-PLAN-v1",
        "ADV-2020-PLAN-v1",
        "BC-2020-PLAN-v1",
        "JOUR-2024-PLAN-v1",
        "RTV-2024-PLAN-v1",
        "ADV-2024-PLAN-v1",
        "BC-2024-PLAN-v1",
    ):
        assert expected in codes

    # Verify CFF-hash repair decodes BC-2020-PLAN-v1 (different FzBookMaker1 font layout) cleanly
    p_jc20 = docs_dir / "新闻与传播学院2020版本科专业培养方案.pdf"
    res_bc = Parser().parse_document(p_jc20, "BC-2020-PLAN-v1")
    courses_bc, conflicts_bc = extract_courses_from_blocks(
        res_bc.blocks, "播音与主持艺术", 2020
    )
    assert len(conflicts_bc) == 0
    by_code = {c["course_code"]: c for c in courses_bc}
    assert "720GS001" in by_code
    assert by_code["720GS001"]["credit"] == 3.0
    assert "634ZH001" in by_code
    assert by_code["634ZH001"]["course_name_std"] == "播音学概论"
