"""教务系统爬虫与网页表格转换的单元测试（不依赖真实浏览器）。"""
from __future__ import annotations

from app.modules.credit.scraper import ScrapeError, _collect_tabs, _pick_tab
from app.modules.credit.analyzer import CreditAnalyzer


def test_collect_tabs_from_diagnose():
    data = {
        "ok": True,
        "available": {
            "tabs": [
                {"tabId": 1, "title": "课程培养方案 RAG 问答系统", "url": "http://127.0.0.1:8000/", "active": True},
                {"tabId": 2, "title": "学生成绩", "url": "https://jw.ncu.edu.cn/xscj", "active": False},
            ],
            "groups": [
                {"groupId": 7, "title": "教务", "tabs": [{"tabId": 3, "title": "成绩单", "url": "https://jw.ncu.edu.cn/cjcx", "active": False}]},
            ],
        },
        "claimed": [],
    }
    tabs = _collect_tabs(data)
    assert {t["tabId"] for t in tabs} == {1, 2, 3}


def test_pick_tab_prefers_jw_keywords_and_excludes_self():
    tabs = [
        {"tabId": 1, "title": "课程培养方案 RAG 问答系统", "url": "http://127.0.0.1:8000/", "active": True},
        {"tabId": 2, "title": "学生成绩", "url": "https://jw.ncu.edu.cn/xscj", "active": False},
    ]
    assert _pick_tab(tabs)["tabId"] == 2


def test_pick_tab_excludes_cas_login():
    tabs = [
        {"tabId": 1, "title": "统一身份认证", "url": "https://cas.ncu.edu.cn:8443/cas/login", "active": False},
        {"tabId": 2, "title": "成绩查询", "url": "https://jw.ncu.edu.cn/cjcx", "active": False},
    ]
    assert _pick_tab(tabs)["tabId"] == 2


def test_pick_tab_no_candidate_raises():
    tabs = [
        {"tabId": 1, "title": "课程培养方案 RAG 问答系统", "url": "http://127.0.0.1:8000/", "active": True},
    ]
    try:
        _pick_tab(tabs)
        assert False, "should raise"
    except ScrapeError:
        pass


def test_rows_from_tables_parses_transcript_like_table():
    # 模拟教务系统成绩单表格：课程号 / 课程名 / 学分 / 成绩
    table = [
        ["课程号", "课程名", "学分", "成绩"],
        ["720GS001", "思想道德与法治", "3", "85"],
        ["620GT001", "体育（1）", "1", "90"],
    ]
    rows = CreditAnalyzer.rows_from_tables([table])
    assert len(rows) == 2
    assert rows[0].code == "720GS001"
    assert rows[0].name == "思想道德与法治"
    assert rows[0].credit == 3.0
    assert rows[0].score == "85"


def test_rows_from_tables_skips_non_transcript_table():
    table = [
        ["学期", "平均绩点"],
        ["2023-2024-1", "3.5"],
    ]
    assert CreditAnalyzer.rows_from_tables([table]) == []
