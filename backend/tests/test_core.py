"""核心函数单元测试：小计识别、字段对齐、回查、归一、检索。"""
from __future__ import annotations

import pytest

from app.modules.parser.parser import _detect_subtotal, _build_table
from app.modules.chunker.chunker import _row_to_text, _extract_course_fields, _locate_columns
from app.modules.verifier.verifier import AssertionVerifier
from app.modules.query.understanding import IntentClassifier, canonicalize


# ---------- 小计行识别（§8.1 函数 1） ----------

@pytest.mark.parametrize("row", [
    ["小计", "", "41.5"],
    ["合计", "", ""],
    ["总 计", "3", "10"],
    ["数据结构", "", "4"],
])
def test_detect_subtotal(row):
    expected = any(k in "".join(row) for k in ["小计", "合计", "总计", "合 计", "总 计", "小 计"])
    assert _detect_subtotal(row) is expected


def test_detect_subtotal_normal_course_not_flagged():
    row = ["数据结构与算法", "02030003", "4", "专业核心"]
    assert _detect_subtotal(row) is False


# ---------- 表格字段对齐（§8.1 函数 2） ----------

def test_row_to_text_aligns_fields():
    headers = ["课程名称", "课程编号", "学分", "课程模块"]
    cells = ["数据结构与算法", "02030003", "4", "专业核心"]
    col_idx = _locate_columns(headers)
    fields = _extract_course_fields(headers, cells, col_idx)
    assert fields["course_name"] == "数据结构与算法"
    assert fields["course_code"] == "02030003"
    assert fields["credit"] == 4.0
    text = _row_to_text(headers, cells)
    assert "数据结构与算法" in text and "02030003" in text


def test_row_to_text_no_field_swap():
    """字段名与值不得错位：学分列的值必须是学分。"""
    headers = ["课程名称", "学分", "总学时"]
    cells = ["计算机网络", "3.5", "56"]
    col_idx = _locate_columns(headers)
    fields = _extract_course_fields(headers, cells, col_idx)
    assert fields["credit"] == 3.5
    assert fields["hours"] == 56.0


# ---------- 断言回查（§8.1 函数 3） ----------

class _Hit:
    def __init__(self, text, is_subtotal=False):
        self.text = text
        self.is_subtotal = is_subtotal


def test_back_check_supported_number_passes():
    v = AssertionVerifier()
    hits = [_Hit("数据结构与算法 学分：4 课程模块：专业核心")]
    assert v.back_check("数据结构 4 学分。[1]", hits).passed


def test_back_check_unsupported_number_fails():
    v = AssertionVerifier()
    hits = [_Hit("数据结构与算法 学分：4")]
    verdict = v.back_check("数据结构 5 学分。[1]", hits)
    assert not verdict.passed
    assert "5" in verdict.unsupported_numbers


def test_back_check_subtotal_misuse():
    v = AssertionVerifier()
    hits = [_Hit("小计 41.5（该表课程学分之和）", is_subtotal=True)]
    verdict = v.back_check("专业教育课要求 41.5 学分。[1]", hits)
    assert not verdict.passed
    assert verdict.subtotal_misuse


# ---------- 意图判别 ----------

def test_intent_out_of_scope():
    c = IntentClassifier()
    r = c.classify("帮我排一下大二的课表")
    assert r.intent == "out_of_scope"


def test_intent_credit():
    c = IntentClassifier()
    r = c.classify("我专业教育课还差多少学分？")
    assert r.intent == "credit"


def test_intent_factual():
    c = IntentClassifier()
    r = c.classify("数据结构这门课几学分？")
    assert r.intent == "factual"


# ---------- 规范化 ----------

def test_canonicalize_fullwidth_bracket():
    # 去括号（方案 §6.2.1：去括号后不保留括号内语言标识）
    assert canonicalize("面向对象程序设计（Java）") == "面向对象程序设计"
    assert canonicalize("０１２３") == "0123"
