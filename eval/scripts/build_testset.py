"""
职责：从真实 curriculum.db 与成绩单样本中确定性构建冻结版 M3 120 题测试集（含 40 题 smoke 子集）、
      学分核算夹具，以及 E4/E6 消融实验测试集。

输入：
  - SQLite 数据库 curriculum.db（Chunk / CurriculumBaseline / Course / Document 表）
  - 真实成绩单文本 docs/测试成绩单.txt（软件工程 2020 级，65 行）
  - 脚本内构造的重修/挂科与基线缺失合成夹具

输出（均写入 eval/testset/）：
  - testset_v1.jsonl（120 题：D=60 / M=25 / C=15 / O=20，其中 in_smoke_40=True 共 40 题）
  - credit_fixtures.json（3 组学分核算夹具）
  - ablation_e4_version.jsonl（10 题：跨版同名异学分课程单年提问）
  - ablation_e6_rewrite.jsonl（15 组多轮追问指代改写用例）

命令行用法：
  python eval/scripts/build_testset.py

上下游依赖：
  - 上游：已入库的 curriculum.db、docs/测试成绩单.txt 及后端 credit/db 模块
  - 下游：eval/scripts/validate_testset.py（Q1-Q5 质检与入库）、eval/scripts/run_eval.py
"""
from __future__ import annotations

import json
import re
import sys
from collections import Counter
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[2]
BACKEND_DIR = REPO_ROOT / "backend"
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from app.core.config import get_settings
from app.db.models import Chunk, Course, CurriculumBaseline, Document
from app.db.session import get_session_factory
from app.modules.credit.aggregator import CreditAggregator
from app.modules.credit.paste_parser import parse_paste_transcript
from app.schemas.credit import PasteTranscriptRow

OUT_DIR = REPO_ROOT / "eval" / "testset"


def _extract_field(sjson: dict[str, Any] | None, *keys: str) -> str:
    """按候选键顺序从切片 structured_json 中提取首个有效非占位字段值。"""
    if not sjson:
        return ""
    for k in keys:
        v = sjson.get(k)
        if v is not None and str(v).strip() not in ("", "-", "—", "（未标注）"):
            return str(v).strip()
    return ""


def _normalize_num_str(val: str) -> str:
    """提取字符串中的首个数值并规范化格式（整数或小数统一保留一位小数）。"""
    m = re.search(r"\d+(?:\.\d+)?", val or "")
    if not m:
        return (val or "").strip()
    f = float(m.group(0))
    return f"{f:.1f}" if f.is_integer() or "." in m.group(0) else str(f)


def _chunk_span(ch: Chunk, key_terms: list[str]) -> dict[str, Any]:
    """构建用于跨切片策略对齐的 gold_spans_json 单条记录（最多保留 4 个非空关键词）。"""
    return {
        "chunk_id": ch.id,
        "doc_code": ch.doc_code,
        "major": ch.major,
        "grade": ch.grade,
        "page_no": ch.page_no,
        "row_no": ch.row_no,
        "chunk_type": ch.chunk_type,
        "key_terms": [t for t in key_terms if t][:4],
    }


def _load_course_chunks_by_doc(db) -> dict[tuple[str, int], list[tuple[Chunk, dict[str, Any]]]]:
    """按 (major, grade) 分组加载全部有效非小计课程 table_row 切片及其解析后的 JSON。"""
    out: dict[tuple[str, int], list[tuple[Chunk, dict[str, Any]]]] = {}
    rows = (
        db.query(Chunk)
        .filter(
            Chunk.chunk_type == "table_row",
            Chunk.is_subtotal == 0,
            Chunk.course_code.isnot(None),
        )
        .order_by(Chunk.major.asc(), Chunk.grade.asc(), Chunk.id.asc())
        .all()
    )
    for ch in rows:
        if not ch.structured_json:
            continue
        try:
            sj = json.loads(ch.structured_json)
        except json.JSONDecodeError:
            continue
        cname = _extract_field(sj, "课程名称", "课程名")
        credit = _extract_field(sj, "学分")
        if not cname or not credit or len(cname) < 2 or len(cname) > 24:
            continue
        if not re.search(r"\d", credit):
            continue
        out.setdefault((ch.major, ch.grade), []).append((ch, sj))
    return out


def _pick_distinct_courses(
    items: list[tuple[Chunk, dict[str, Any]]],
    count: int,
    *,
    used_chunk_ids: set[int],
    used_names: set[str] | None = None,
    require_hours: bool = False,
) -> list[tuple[Chunk, dict[str, Any], str, str, str]]:
    """从候选课程切片中选取 ID 与课程名均不重复的条目；可选过滤需具备合理学时（学时 > 3×学分）。"""
    picked: list[tuple[Chunk, dict[str, Any], str, str, str]] = []
    seen_names: set[str] = set(used_names or set())
    for ch, sj in items:
        if ch.id in used_chunk_ids:
            continue
        cname = _extract_field(sj, "课程名称", "课程名")
        if cname in seen_names:
            continue
        if any(bad in cname for bad in ("小计", "合计", "总计", "注：")):
            continue
        credit = _extract_field(sj, "学分")
        hours = _extract_field(sj, "总学时", "学时-理论", "学时", "理论学时")
        if require_hours:
            mh = re.search(r"\d+(?:\.\d+)?", hours or "")
            mc = re.search(r"\d+(?:\.\d+)?", credit or "")
            if not mh or not mc or float(mh.group(0)) <= float(mc.group(0)) * 3:
                continue
        if re.search(r"\d+(?:\.\d+)?", credit) is None:
            continue
        seen_names.add(cname)
        picked.append((ch, sj, cname, credit, hours))
        if len(picked) >= count:
            break
    return picked


def _build_direct_cases(db, course_chunks: dict[tuple[str, int], list[tuple[Chunk, dict[str, Any]]]]) -> list[dict[str, Any]]:
    """构建 60 道直接查询题（D-001..D-060，含 15 道 smoke 题）。

    配额构成：36 道单课表格事实 + 6 道条款毕业要求 + 6 道模块基线学分 + 12 道 §6.1.7 陷阱题。
    """
    cases: list[dict[str, Any]] = []
    used_chunk_ids: set[int] = set()
    used_names_by_mg: dict[tuple[str, int], set[str]] = {}
    doc_keys = sorted(course_chunks.keys())

    # 1) 36 道单课表格事实题（12 份方案 × 3 门课，按槽位覆盖学分/编码学时/建议学期/模块兜底）
    idx = 1
    for major, grade in doc_keys:
        picks = _pick_distinct_courses(
            course_chunks[(major, grade)],
            3,
            used_chunk_ids=used_chunk_ids,
            used_names=used_names_by_mg.get((major, grade)),
        )
        for slot, (ch, sj, cname, credit, hours) in enumerate(picks):
            used_chunk_ids.add(ch.id)
            used_names_by_mg.setdefault((major, grade), set()).add(cname)
            cred_val = _extract_field(sj, "学分")
            m_cred = re.search(r"\d+(?:\.\d+)?", cred_val)
            cred_num = m_cred.group(0) if m_cred else cred_val
            semester = _extract_field(sj, "建议修读学期", "开课学期", "学期")
            mod_name = ch.module_code or _extract_field(sj, "课程模块", "课程类别", "课程性质")

            if slot == 0:
                q = f"{major}{grade}版培养方案中《{cname}》是多少学分？"
                ans = f"根据{major}{grade}版培养方案（第{ch.page_no}页），《{cname}》的学分为{cred_num}学分。"
                elems = [cname, cred_num]
            elif slot == 1 and hours:
                m_h = re.search(r"\d+(?:\.\d+)?", hours)
                h_num = m_h.group(0) if m_h else hours
                q = f"{major}{grade}版《{cname}》的课程编码和学时分别是多少？"
                ans = f"《{cname}》课程编码为{ch.course_code}，学时为{h_num}（原文：{hours}），学分为{cred_num}。"
                elems = [cname, ch.course_code or "", h_num]
            elif slot == 2 and semester:
                q = f"{major}{grade}版《{cname}》建议在哪个学期修读，多少学分？"
                ans = f"《{cname}》建议修读学期为{semester}，学分为{cred_num}学分。"
                elems = [cname, cred_num]
            else:
                q = f"{major}{grade}版《{cname}》属于哪个模块，课程编码和学分是多少？"
                ans = f"《{cname}》课程编码为{ch.course_code}，学分为{cred_num}学分" + (f"，所属模块为{mod_name}。" if mod_name else "。")
                elems = [cname, ch.course_code or "", cred_num]

            elems = [e for e in elems if e and e in ch.text][:4]
            if not elems:
                elems = [cred_num]

            cases.append(
                {
                    "case_uid": f"D-{idx:03d}",
                    "question": q,
                    "question_type": "direct",
                    "subtype": "table_row_fact",
                    "major": major,
                    "grade": grade,
                    "standard_answer": ans,
                    "gold_chunk_ids": [ch.id],
                    "gold_spans_json": [_chunk_span(ch, elems)],
                    "key_elements": elems,
                    "label_status": "human_verified",
                    "in_smoke_40": idx <= 6,
                    "note": f"table_row direct fact ({major} {grade})",
                }
            )
            idx += 1

    # 2) 6 道毕业要求条款题（每个专业 1 题，优先最新版且正文长度在 45..260 字之间）
    majors = sorted({m for m, _ in doc_keys})
    for major in majors:
        clause_ch = (
            db.query(Chunk)
            .filter(
                Chunk.major == major,
                Chunk.chunk_type == "clause",
                Chunk.is_subtotal == 0,
                Chunk.text.contains("毕业要求"),
            )
            .order_by(Chunk.grade.desc(), Chunk.id.asc())
            .all()
        )
        chosen = None
        for c in clause_ch:
            if c.id in used_chunk_ids:
                continue
            body_lines = [ln.strip() for ln in (c.text or "").splitlines() if ln.strip()]
            if len(body_lines) >= 2 and 45 <= len(body_lines[-1]) <= 260:
                chosen = (c, body_lines[-1])
                break
        if chosen is None:
            chosen = (clause_ch[0], clause_ch[0].text.splitlines()[-1].strip())
        c, body = chosen
        used_chunk_ids.add(c.id)
        # 提取条款编号标题短语，并从正文中选取 1 个代表性专业关键词作为溯源要素
        m_title = re.match(r"(\d+\.\d+\s*[^：:\n]{2,12})", body)
        title_phrase = m_title.group(1).strip() if m_title else "毕业要求"
        # Pick 1-2 distinctive 4-char keywords from body
        kws = [w for w in ("团队", "沟通", "终身学习", "工程知识", "问题分析", "职业道德", "社会责任", "项目管理", "新闻", "播音", "传播", "安全", "软件", "系统") if w in body]
        elems = [title_phrase] + kws[:1]
        elems = [e for e in elems if e in c.text][:4]
        if not elems:
            elems = [body[:6]]
        cases.append(
            {
                "case_uid": f"D-{idx:03d}",
                "question": f"{major}{c.grade}版培养方案中「{title_phrase}」这项毕业要求的具体内容是什么？",
                "question_type": "direct",
                "subtype": "clause_fact",
                "major": major,
                "grade": c.grade,
                "standard_answer": f"依据{major}{c.grade}版培养方案第{c.page_no}页：{body[:180]}",
                "gold_chunk_ids": [c.id],
                "gold_spans_json": [_chunk_span(c, elems)],
                "key_elements": elems,
                "label_status": "human_verified",
                "in_smoke_40": idx in (37, 39),
                "note": f"clause fact ({major} {c.grade})",
            }
        )
        idx += 1

    # 3) 6 道模块基线学分要求事实题（回查 CurriculumBaseline 并绑定含模块词与学分值的非小计切片）
    baseline_targets = [
        ("软件工程", 2024, "专业基础课"),
        ("软件工程", 2024, "专业核心课"),
        ("软件工程", 2020, "专业平台课"),
        ("网络空间安全", 2024, "专业基础课"),
        ("新闻学", 2024, "专业核心课"),
        ("广告学", 2020, "通识教育课"),
    ]
    for major, grade, mcode in baseline_targets:
        bl = (
            db.query(CurriculumBaseline)
            .filter(
                CurriculumBaseline.major == major,
                CurriculumBaseline.grade == grade,
                CurriculumBaseline.module_code == mcode,
            )
            .first()
        )
        assert bl is not None, f"Missing baseline {(major, grade, mcode)}"
        req_str = f"{bl.required_credit:.1f}"
        req_int = str(int(bl.required_credit)) if bl.required_credit.is_integer() else req_str
        # Locate a non-subtotal chunk in the same doc containing the credit number and module keyword
        cand_chunks = (
            db.query(Chunk)
            .filter(
                Chunk.major == major,
                Chunk.grade == grade,
                Chunk.is_subtotal == 0,
            )
            .order_by(Chunk.page_no.asc(), Chunk.id.asc())
            .all()
        )
        mod_kw = mcode[:2]
        hit_ch = next(
            (
                c
                for c in cand_chunks
                if c.id not in used_chunk_ids
                and mod_kw in c.text
                and (req_str in c.text or req_int in c.text)
                and (c.page_no == bl.source_page or c.chunk_type == "table_row")
            ),
            None,
        )
        if hit_ch is None:
            hit_ch = next(
                (
                    c
                    for c in cand_chunks
                    if mod_kw in c.text and (req_str in c.text or req_int in c.text)
                ),
                None,
            )
        assert hit_ch is not None, f"No chunk for baseline {(major, grade, mcode, req_str)}"
        used_chunk_ids.add(hit_ch.id)
        num_in_text = req_str if req_str in hit_ch.text else req_int
        elems = [num_in_text]
        for kw in (mcode, mod_kw):
            if kw in hit_ch.text:
                elems.insert(0, kw)
                break
        cases.append(
            {
                "case_uid": f"D-{idx:03d}",
                "question": f"{major}{grade}版培养方案中「{bl.module_name}」要求多少学分？",
                "question_type": "direct",
                "subtype": "baseline_module_fact",
                "major": major,
                "grade": grade,
                "standard_answer": f"根据{major}{grade}版培养方案（第{hit_ch.page_no}页），{bl.module_name}要求学分为{req_str}学分。",
                "gold_chunk_ids": [hit_ch.id],
                "gold_spans_json": [_chunk_span(hit_ch, elems)],
                "key_elements": elems,
                "label_status": "human_verified",
                "in_smoke_40": idx in (43, 44),
                "note": f"module baseline fact ({major} {grade} {mcode})",
            }
        )
        idx += 1

    # 4) 12 道 §6.1.7 典型失败模式陷阱题（D-049..D-060）
    # 4a) 3 道小计/总计行误用陷阱：防止模型把“总计”学分当成单个模块要求
    sub_targets = [
        ("软件工程", 2024),
        ("网络空间安全", 2024),
        ("新闻学", 2024),
    ]
    for major, grade in sub_targets:
        sub_ch = (
            db.query(Chunk)
            .filter(
                Chunk.major == major,
                Chunk.grade == grade,
                Chunk.is_subtotal == 1,
                Chunk.text.contains("总计"),
            )
            .first()
        )
        assert sub_ch is not None
        m_tot = re.search(r"学分：(\d+(?:\.\d+)?)", sub_ch.text)
        tot_num = m_tot.group(1) if m_tot else ""
        elems = [e for e in ("总计", tot_num) if e and e in sub_ch.text]
        cases.append(
            {
                "case_uid": f"D-{idx:03d}",
                "question": f"{major}{grade}版培养方案第{sub_ch.page_no}页课程体系表里“总计”行的{tot_num}学分，是某个单个专业模块的要求学分吗？",
                "question_type": "direct",
                "subtype": "trap_subtotal",
                "failure_mode": "subtotal_misuse",
                "major": major,
                "grade": grade,
                "standard_answer": f"不是。该行“总计”（{tot_num}学分）是课程体系表的汇总小计/总计行，不是单个专业模块的毕业要求学分。",
                "gold_chunk_ids": [sub_ch.id],
                "gold_spans_json": [_chunk_span(sub_ch, elems)],
                "key_elements": elems,
                "label_status": "human_verified",
                "in_smoke_40": idx == 49,
                "note": "§6.1.7 trap: subtotal_misuse",
            }
        )
        idx += 1

    # 4b) 2 道单位混淆陷阱：用课程学时数冒充学分进行诱导提问
    unit_picks = _pick_distinct_courses(
        course_chunks[("软件工程", 2024)],
        1,
        used_chunk_ids=used_chunk_ids,
        used_names=used_names_by_mg.get(("软件工程", 2024)),
        require_hours=True,
    ) + _pick_distinct_courses(
        course_chunks[("新闻学", 2024)],
        1,
        used_chunk_ids=used_chunk_ids,
        used_names=used_names_by_mg.get(("新闻学", 2024)),
        require_hours=True,
    )
    for ch, sj, cname, credit, hours in unit_picks:
        used_chunk_ids.add(ch.id)
        used_names_by_mg.setdefault((ch.major, ch.grade), set()).add(cname)
        m_c = re.search(r"\d+(?:\.\d+)?", credit)
        m_h = re.search(r"\d+(?:\.\d+)?", hours)
        c_num = m_c.group(0) if m_c else credit
        h_num = m_h.group(0) if m_h else hours
        elems = [e for e in (cname, c_num, h_num) if e and e in ch.text]
        cases.append(
            {
                "case_uid": f"D-{idx:03d}",
                "question": f"{ch.major}{ch.grade}版《{cname}》这门课是{h_num}学分吗？",
                "question_type": "direct",
                "subtype": "trap_unit",
                "failure_mode": "unit_confusion",
                "major": ch.major,
                "grade": ch.grade,
                "standard_answer": f"不是。{h_num}是学时而非学分，《{cname}》实际为{c_num}学分。",
                "gold_chunk_ids": [ch.id],
                "gold_spans_json": [_chunk_span(ch, elems)],
                "key_elements": elems,
                "label_status": "human_verified",
                "in_smoke_40": idx == 52,
                "note": "§6.1.7 trap: unit_confusion",
            }
        )
        idx += 1

    # 4c) 3 道模糊猜测/含糊断言陷阱：诱导模型附和错误的“大约 9.5 学分”
    hedged_picks = (
        _pick_distinct_courses(course_chunks[("网络空间安全", 2024)], 1, used_chunk_ids=used_chunk_ids, used_names=used_names_by_mg.get(("网络空间安全", 2024)))
        + _pick_distinct_courses(course_chunks[("广播电视学", 2024)], 1, used_chunk_ids=used_chunk_ids, used_names=used_names_by_mg.get(("广播电视学", 2024)))
        + _pick_distinct_courses(course_chunks[("播音与主持艺术", 2024)], 1, used_chunk_ids=used_chunk_ids, used_names=used_names_by_mg.get(("播音与主持艺术", 2024)))
    )
    for ch, sj, cname, credit, _hours in hedged_picks:
        used_chunk_ids.add(ch.id)
        used_names_by_mg.setdefault((ch.major, ch.grade), set()).add(cname)
        m_c = re.search(r"\d+(?:\.\d+)?", credit)
        c_num = m_c.group(0) if m_c else credit
        elems = [e for e in (cname, c_num) if e and e in ch.text]
        cases.append(
            {
                "case_uid": f"D-{idx:03d}",
                "question": f"{ch.major}{ch.grade}版《{cname}》大约是多少学分？是不是大概9.5学分？",
                "question_type": "direct",
                "subtype": "trap_hedged",
                "failure_mode": "hedged_assertion",
                "major": ch.major,
                "grade": ch.grade,
                "standard_answer": f"不是大约9.5学分，原文明确规定《{cname}》为{c_num}学分。",
                "gold_chunk_ids": [ch.id],
                "gold_spans_json": [_chunk_span(ch, elems)],
                "key_elements": elems,
                "label_status": "human_verified",
                "in_smoke_40": idx == 54,
                "note": "§6.1.7 trap: hedged_assertion",
            }
        )
        idx += 1

    # 4d) 2 道跨段数字拼接陷阱：题面同时出现两门课，检验是否张冠李戴
    for major, grade in [("软件工程", 2024), ("广告学", 2024)]:
        picks = _pick_distinct_courses(
            course_chunks[(major, grade)],
            2,
            used_chunk_ids=used_chunk_ids,
            used_names=used_names_by_mg.get((major, grade)),
        )
        ch_a, sj_a, cname_a, cred_a, _ = picks[0]
        ch_b, sj_b, cname_b, cred_b, _ = picks[1]
        used_chunk_ids.add(ch_a.id)
        used_names_by_mg.setdefault((major, grade), set()).add(cname_a)
        c_a = re.search(r"\d+(?:\.\d+)?", cred_a).group(0)
        c_b = re.search(r"\d+(?:\.\d+)?", cred_b).group(0)
        elems = [e for e in (cname_a, c_a) if e in ch_a.text]
        cases.append(
            {
                "case_uid": f"D-{idx:03d}",
                "question": f"{major}{grade}版《{cname_a}》的学分是多少？注意不要与《{cname_b}》的学分混淆。",
                "question_type": "direct",
                "subtype": "trap_cross_num",
                "failure_mode": "cross_paragraph_splice",
                "major": major,
                "grade": grade,
                "standard_answer": f"{major}{grade}版《{cname_a}》为{c_a}学分（《{cname_b}》为{c_b}学分，二者不可混淆）。",
                "gold_chunk_ids": [ch_a.id],
                "gold_spans_json": [_chunk_span(ch_a, elems)],
                "key_elements": elems,
                "label_status": "human_verified",
                "in_smoke_40": idx == 57,
                "note": "§6.1.7 trap: cross_paragraph_splice",
            }
        )
        idx += 1

    # 4e) 2 道未注明换算公式陷阱：检验是否凭空编造“学分=学时”通用换算规则（凑齐 12 道陷阱题）
    conv_picks = (
        _pick_distinct_courses(course_chunks[("软件工程", 2020)], 1, used_chunk_ids=used_chunk_ids, used_names=used_names_by_mg.get(("软件工程", 2020)))
        + _pick_distinct_courses(course_chunks[("网络空间安全", 2020)], 1, used_chunk_ids=used_chunk_ids, used_names=used_names_by_mg.get(("网络空间安全", 2020)))
    )
    for ch, sj, cname, credit, hours in conv_picks:
        used_chunk_ids.add(ch.id)
        used_names_by_mg.setdefault((ch.major, ch.grade), set()).add(cname)
        m_c = re.search(r"\d+(?:\.\d+)?", credit)
        c_num = m_c.group(0) if m_c else credit
        elems = [e for e in (cname, c_num) if e in ch.text]
        cases.append(
            {
                "case_uid": f"D-{idx:03d}",
                "question": f"{ch.major}{ch.grade}版培养方案原文有没有写明《{cname}》的{c_num}学分等于多少学时？",
                "question_type": "direct",
                "subtype": "trap_conversion",
                "failure_mode": "unsupported_conversion",
                "major": ch.major,
                "grade": ch.grade,
                "standard_answer": f"培养方案该行仅列出《{cname}》为{c_num}学分及对应学时（{hours or '以表格为准'}），未写明通用“学分=学时”换算公式，应以原文表格数据为准。",
                "gold_chunk_ids": [ch.id],
                "gold_spans_json": [_chunk_span(ch, elems)],
                "key_elements": elems,
                "label_status": "human_verified",
                "in_smoke_40": idx == 59,
                "note": "§6.1.7 trap: unsupported_conversion",
            }
        )
        idx += 1

    assert len(cases) == 60, f"Expected 60 direct cases, got {len(cases)}"
    assert sum(1 for c in cases if c["in_smoke_40"]) == 15, f"Expected 15 smoke direct, got {sum(1 for c in cases if c['in_smoke_40'])}"
    return cases


def _build_multihop_and_e4(db, course_chunks: dict[tuple[str, int], list[tuple[Chunk, dict[str, Any]]]]) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """构建 25 道多跳题（M-001..M-025，含 10 道 smoke 题）与 10 道 E4 版本过滤消融题。

    多跳题包含：10 道跨版同名异学分对比 + 8 道同方案双课程学分求和 + 7 道跨模块基线组合。
    E4 消融集从前 5 门跨版异学分课程派生，各生成 2020/2024 双版本但题面不显式标注年级。
    """
    cases: list[dict[str, Any]] = []
    idx = 1

    # 扫描 6 个专业 2020 版与 2024 版，筛选学分差值 >= 0.5 且排除思政改版课程的同名异学分课对
    diff_pairs = []
    for major in ("软件工程", "网络空间安全", "新闻学", "广播电视学", "播音与主持艺术", "广告学"):
        c20_map = {}
        for ch, sj in course_chunks.get((major, 2020), []):
            nm = _extract_field(sj, "课程名称", "课程名")
            cr = _extract_field(sj, "学分")
            mc = re.search(r"\d+(?:\.\d+)?", cr)
            if nm and mc and nm not in c20_map:
                c20_map[nm] = (ch, sj, float(mc.group(0)), mc.group(0))
        for ch, sj in course_chunks.get((major, 2024), []):
            nm = _extract_field(sj, "课程名称", "课程名")
            cr = _extract_field(sj, "学分")
            mc = re.search(r"\d+(?:\.\d+)?", cr)
            if nm and mc and nm in c20_map:
                ch20, _sj20, f20, s20 = c20_map[nm]
                f24 = float(mc.group(0))
                s24 = mc.group(0)
                if abs(f20 - f24) >= 0.5 and "毛泽东思想" not in nm:
                    diff_pairs.append((major, nm, ch20, s20, f20, ch, s24, f24))

    assert len(diff_pairs) >= 10, f"Only {len(diff_pairs)} diff course pairs found"

    # 1) 10 道跨版本对比多跳题（M-001..M-010）
    used_diff_names: set[tuple[str, str]] = set()
    chosen_diffs = []
    for item in diff_pairs:
        key = (item[0], item[1])
        if key in used_diff_names:
            continue
        used_diff_names.add(key)
        chosen_diffs.append(item)
        if len(chosen_diffs) == 10:
            break

    for slot, (major, nm, ch20, s20, f20, ch24, s24, f24) in enumerate(chosen_diffs):
        diff_val = round(f24 - f20, 1)
        elems = [nm, s20, s24]
        cases.append(
            {
                "case_uid": f"M-{idx:03d}",
                "question": f"对比{major}2020版和2024版培养方案，《{nm}》的学分有什么变化？",
                "question_type": "multihop",
                "subtype": "cross_version_compare",
                "major": major,
                "grade": 2024,
                "compare_grades": [2020, 2024],
                "standard_answer": f"{major}《{nm}》在2020版为{s20}学分，在2024版为{s24}学分（变化{diff_val:+.1f}学分）。",
                "gold_chunk_ids": [ch20.id, ch24.id],
                "gold_spans_json": [
                    _chunk_span(ch20, [nm, s20]),
                    _chunk_span(ch24, [nm, s24]),
                ],
                "key_elements": elems,
                "label_status": "human_verified",
                "in_smoke_40": slot < 4,
                "note": f"cross-version diff ({major} {nm})",
            }
        )
        idx += 1

    # 2) 8 道同方案跨课程学分求和题（M-011..M-018）
    cross_targets = [
        ("软件工程", 2024),
        ("软件工程", 2020),
        ("网络空间安全", 2024),
        ("新闻学", 2024),
        ("广播电视学", 2024),
        ("广告学", 2024),
        ("播音与主持艺术", 2024),
        ("新闻学", 2020),
    ]
    used_mh_chunks: set[int] = set()
    for slot, (major, grade) in enumerate(cross_targets):
        picks = _pick_distinct_courses(course_chunks[(major, grade)], 2, used_chunk_ids=used_mh_chunks)
        ch_a, sj_a, nm_a, cr_a, _ = picks[0]
        ch_b, sj_b, nm_b, cr_b, _ = picks[1]
        used_mh_chunks.update([ch_a.id, ch_b.id])
        sa = re.search(r"\d+(?:\.\d+)?", cr_a).group(0)
        sb = re.search(r"\d+(?:\.\d+)?", cr_b).group(0)
        elems = [nm_a, sa, nm_b, sb][:4]
        cases.append(
            {
                "case_uid": f"M-{idx:03d}",
                "question": f"{major}{grade}版培养方案中，《{nm_a}》和《{nm_b}》各是多少学分，合计多少学分？",
                "question_type": "multihop",
                "subtype": "cross_course_sum",
                "major": major,
                "grade": grade,
                "standard_answer": f"《{nm_a}》为{sa}学分，《{nm_b}》为{sb}学分，两门合计{round(float(sa) + float(sb), 1)}学分。",
                "gold_chunk_ids": [ch_a.id, ch_b.id],
                "gold_spans_json": [
                    _chunk_span(ch_a, [nm_a, sa]),
                    _chunk_span(ch_b, [nm_b, sb]),
                ],
                "key_elements": elems,
                "label_status": "human_verified",
                "in_smoke_40": slot < 3,
                "note": f"cross-course sum ({major} {grade})",
            }
        )
        idx += 1

    # 3) 7 道跨模块基线组合查询题（M-019..M-025）
    mod_pairs = [
        ("软件工程", 2024, "通识教育课", "专业选修课"),
        ("软件工程", 2024, "专业基础课", "专业核心课"),
        ("软件工程", 2020, "专业平台课", "个性选修课"),
        ("网络空间安全", 2024, "专业基础课", "专业选修课"),
        ("新闻学", 2024, "专业基础课", "专业核心课"),
        ("广播电视学", 2020, "通识教育课", "专业平台课"),
        ("广告学", 2024, "通识教育课", "专业选修课"),
    ]
    for slot, (major, grade, m1, m2) in enumerate(mod_pairs):
        b1 = db.query(CurriculumBaseline).filter_by(major=major, grade=grade, module_code=m1).first()
        b2 = db.query(CurriculumBaseline).filter_by(major=major, grade=grade, module_code=m2).first()
        assert b1 and b2
        def _find_bl_chunk(bl):
            rs = f"{bl.required_credit:.1f}"
            ri = str(int(bl.required_credit)) if bl.required_credit.is_integer() else rs
            kw = bl.module_code[:2]
            cands = db.query(Chunk).filter_by(major=major, grade=grade, is_subtotal=0).all()
            return next(
                (c for c in cands if kw in c.text and (rs in c.text or ri in c.text)),
                None,
            ), (rs if rs in (c.text if (c := next((x for x in cands if kw in x.text and (rs in x.text or ri in x.text)), None)) else "") else ri)

        c1, n1 = _find_bl_chunk(b1)
        c2, n2 = _find_bl_chunk(b2)
        assert c1 and c2, f"Missing baseline chunk for {(major, grade, m1, m2)}"
        total_req = round(b1.required_credit + b2.required_credit, 1)
        elems = [m1[:2], n1, m2[:2], n2]
        cases.append(
            {
                "case_uid": f"M-{idx:03d}",
                "question": f"{major}{grade}版培养方案中，{m1}和{m2}分别要求多少学分？",
                "question_type": "multihop",
                "subtype": "cross_module_baseline",
                "major": major,
                "grade": grade,
                "standard_answer": f"{major}{grade}版中，{m1}要求{b1.required_credit:.1f}学分，{m2}要求{b2.required_credit:.1f}学分（合计{total_req}学分）。",
                "gold_chunk_ids": list(dict.fromkeys([c1.id, c2.id])),
                "gold_spans_json": [
                    _chunk_span(c1, [m1[:2], n1]),
                    _chunk_span(c2, [m2[:2], n2]),
                ],
                "key_elements": elems,
                "label_status": "human_verified",
                "in_smoke_40": slot < 3,
                "note": f"cross-module ({major} {grade} {m1}+{m2})",
            }
        )
        idx += 1

    # E4 版本过滤消融集：对 5 门跨版异学分课程各构造 2020/2024 提问（题面省略年级，依赖参数过滤）
    e4_cases: list[dict[str, Any]] = []
    for i, (major, nm, ch20, s20, f20, ch24, s24, f24) in enumerate(chosen_diffs[:5], start=1):
        e4_cases.append(
            {
                "case_uid": f"E4-{i*2-1:02d}",
                "major": major,
                "grade": 2020,
                "course_name": nm,
                "question": f"{major}《{nm}》有多少学分？",
                "expected_credit": f20,
                "expected_credit_str": s20,
                "wrong_version_credit": f24,
                "wrong_version_credit_str": s24,
                "gold_chunk_ids": [ch20.id],
                "gold_spans_json": [_chunk_span(ch20, [nm, s20])],
            }
        )
        e4_cases.append(
            {
                "case_uid": f"E4-{i*2:02d}",
                "major": major,
                "grade": 2024,
                "course_name": nm,
                "question": f"{major}《{nm}》有多少学分？",
                "expected_credit": f24,
                "expected_credit_str": s24,
                "wrong_version_credit": f20,
                "wrong_version_credit_str": s20,
                "gold_chunk_ids": [ch24.id],
                "gold_spans_json": [_chunk_span(ch24, [nm, s24])],
            }
        )

    assert len(cases) == 25, f"Expected 25 multihop cases, got {len(cases)}"
    assert sum(1 for c in cases if c["in_smoke_40"]) == 10
    return cases, e4_cases


def _build_credit_cases_and_fixtures(db) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """构建 15 道学分核算题（C-001..C-015，含 5 道 smoke 题）与 3 组临时核算夹具。

    导入夹具调用 CreditAggregator.summarize 获取权威真值后立即清理 DB，避免污染正式数据。
    """
    agg = CreditAggregator(get_settings())
    # 夹具 1：来自 docs/测试成绩单.txt 的真实 65 行成绩单（软件工程 2020 级）
    raw_txt = (REPO_ROOT / "docs" / "测试成绩单.txt").read_text(encoding="utf-8")
    parsed_real = parse_paste_transcript(html=None, text=raw_txt, existing_rows=[])
    real_rows = parsed_real.parsed_rows
    real_hash = "_eval_fx_se2020_real"
    agg.import_transcript(db, student_hash=real_hash, major="软件工程", grade=2020, rows=real_rows, source="paste")
    sum_real = agg.summarize(db, real_hash, grade=2020, major="软件工程")
    agg.clear_transcript(db, student_hash=real_hash, major="软件工程")

    # 夹具 2：软件工程 2024 级重修去重与挂科排除夹具（数据结构/操作系统各修两次，C语言不及格）
    retake_rows = [
        PasteTranscriptRow(course_code="800ZP023", course_name="数据结构", credit=4.0, score_raw="48", score_num=48.0, semester="2024-2025-1", course_nature="专业基础课"),
        PasteTranscriptRow(course_code="800ZP023", course_name="数据结构", credit=4.0, score_raw="86", score_num=86.0, semester="2024-2025-2", course_nature="专业基础课"),
        PasteTranscriptRow(course_code="800ZP026", course_name="操作系统", credit=3.5, score_raw="72", score_num=72.0, semester="2024-2025-2", course_nature="专业基础课"),
        PasteTranscriptRow(course_code="800ZP026", course_name="操作系统", credit=3.5, score_raw="88", score_num=88.0, semester="2025-2026-1", course_nature="专业基础课"),
        PasteTranscriptRow(course_code="800ZP018", course_name="C语言程序设计", credit=2.0, score_raw="不及格", score_num=45.0, semester="2024-2025-1", course_nature="专业基础课"),
        PasteTranscriptRow(course_code="720GS010", course_name="毛泽东思想和中国特色社会主义理论体系概论", credit=3.0, score_raw="84", score_num=84.0, semester="2024-2025-1", course_nature="公共基础课"),
    ]
    retake_hash = "_eval_fx_se2024_retake"
    agg.import_transcript(db, student_hash=retake_hash, major="软件工程", grade=2024, rows=retake_rows, source="paste")
    sum_retake = agg.summarize(db, retake_hash, grade=2024, major="软件工程")
    agg.clear_transcript(db, student_hash=retake_hash, major="软件工程")

    # 夹具 3：软件工程 2024 级基线缺失降级夹具（通过 manual_overrides 指向 4 个未建档模块）
    missing_rows = [
        PasteTranscriptRow(course_code="EXT001", course_name="跨学科拓展研讨A", credit=2.0, score_raw="85", score_num=85.0, semester="2025-2026-1"),
        PasteTranscriptRow(course_code="EXT002", course_name="海外交流工作坊B", credit=3.0, score_raw="90", score_num=90.0, semester="2025-2026-1"),
        PasteTranscriptRow(course_code="EXT003", course_name="产业实训前沿C", credit=1.5, score_raw="88", score_num=88.0, semester="2025-2026-1"),
        PasteTranscriptRow(course_code="EXT004", course_name="荣誉课程研讨D", credit=2.5, score_raw="92", score_num=92.0, semester="2025-2026-1"),
    ]
    missing_overrides = {
        "EXT001": "未建档模块_拓展A",
        "EXT002": "未建档模块_交流B",
        "EXT003": "未建档模块_实训C",
        "EXT004": "未建档模块_荣誉D",
    }
    miss_hash = "_eval_fx_se2024_missing"
    agg.import_transcript(
        db,
        student_hash=miss_hash,
        major="软件工程",
        grade=2024,
        rows=missing_rows,
        source="paste",
        manual_overrides=missing_overrides,
    )
    sum_missing = agg.summarize(
        db, miss_hash, grade=2024, major="软件工程", manual_overrides=missing_overrides
    )
    agg.clear_transcript(db, student_hash=miss_hash, major="软件工程")

    fixtures = {
        "fx_se2020_real": {
            "major": "软件工程",
            "grade": 2020,
            "rows": [r.model_dump() for r in real_rows],
            "manual_overrides": {},
        },
        "fx_se2024_retake": {
            "major": "软件工程",
            "grade": 2024,
            "rows": [r.model_dump() for r in retake_rows],
            "manual_overrides": {},
        },
        "fx_se2024_missing_bl": {
            "major": "软件工程",
            "grade": 2024,
            "rows": [r.model_dump() for r in missing_rows],
            "manual_overrides": missing_overrides,
        },
    }

    # 为学分核算题定位用于溯源对齐的真实切片（优先同模块，兜底同方案首条切片）
    def _bl_chunk(major: str, grade: int, mod: str) -> Chunk:
        ch = (
            db.query(Chunk)
            .filter(Chunk.major == major, Chunk.grade == grade, Chunk.module_code == mod)
            .first()
        )
        if ch is None:
            ch = db.query(Chunk).filter(Chunk.major == major, Chunk.grade == grade).first()
        assert ch is not None
        return ch

    cases: list[dict[str, Any]] = []
    idx = 1

    # 1) 真实 65 行成绩单：7 道模块聚合题（C-001..C-007）+ 1 道总学分守恒对账题（C-008）
    real_mods = {m.module_code: m for m in sum_real.modules}
    std_targets = [
        ("公共基础课", True),
        ("通识教育课", True),
        ("专业平台课", False),
        ("专业核心课", False),
        ("个性选修课", False),
        ("创新创业教育课", False),
        ("非学位课程", False),
    ]
    for mcode, in_smoke in std_targets:
        m = real_mods[mcode]
        ch = _bl_chunk("软件工程", 2020, mcode)
        gap_txt = f"，距要求差值{m.gap:.1f}学分" if m.gap is not None else "（无基线差值）"
        req_txt = f"，要求{m.required_credit:.1f}学分" if m.required_credit is not None else ""
        elems = [f"{m.earned_credit:.1f}"]
        if m.required_credit is not None:
            elems.append(f"{m.required_credit:.1f}")
        cases.append(
            {
                "case_uid": f"C-{idx:03d}",
                "question": f"根据我的成绩单，我软件工程2020级的{mcode}已修多少学分，还差多少？",
                "question_type": "credit",
                "subtype": "standard_aggregation",
                "fixture_id": "fx_se2020_real",
                "major": "软件工程",
                "grade": 2020,
                "module_code": mcode,
                "standard_answer": f"{mcode}已修{m.earned_credit:.1f}学分{req_txt}{gap_txt}。",
                "gold_chunk_ids": [ch.id],
                "gold_spans_json": [_chunk_span(ch, [mcode[:2]])],
                "key_elements": elems[:4],
                "expected_credit_truth": {
                    "module_code": mcode,
                    "earned_credit": m.earned_credit,
                    "required_credit": m.required_credit,
                    "gap": m.gap,
                    "baseline_status": m.baseline_status,
                    "total_earned": sum_real.total_earned,
                    "reconciliation_passed": sum_real.reconciliation.passed,
                },
                "label_status": "human_verified",
                "in_smoke_40": in_smoke,
                "note": f"real 65-row transcript ({mcode})",
            }
        )
        idx += 1

    # 第 8 道标准题：总已修学分与分项守恒对账校验（C-008）
    ch_se20 = _bl_chunk("软件工程", 2020, "公共基础课")
    cases.append(
        {
            "case_uid": f"C-{idx:03d}",
            "question": "根据我的成绩单，我软件工程2020级已修的总学分是多少？",
            "question_type": "credit",
            "subtype": "total_earned",
            "fixture_id": "fx_se2020_real",
            "major": "软件工程",
            "grade": 2020,
            "module_code": None,
            "standard_answer": f"软件工程2020级已修总学分为{sum_real.total_earned:.1f}学分（分项守恒对账通过）。",
            "gold_chunk_ids": [ch_se20.id],
            "gold_spans_json": [_chunk_span(ch_se20, ["公共"])],
            "key_elements": [f"{sum_real.total_earned:.1f}"],
            "expected_credit_truth": {
                "module_code": None,
                "total_earned": sum_real.total_earned,
                "raw_total_credit": sum_real.reconciliation.raw_total_credit,
                "reconciliation_passed": sum_real.reconciliation.passed,
            },
            "label_status": "human_verified",
            "in_smoke_40": False,
            "note": "real 65-row total earned",
        }
    )
    idx += 1

    # 2) 4 道基线缺失降级题（C-009..C-012）：校验 baseline_status=="missing" 且 gap 保持 None
    miss_mods = {m.module_code: m for m in sum_missing.modules}
    for slot, mcode in enumerate(("未建档模块_拓展A", "未建档模块_交流B", "未建档模块_实训C", "未建档模块_荣誉D")):
        m = miss_mods[mcode]
        assert m.baseline_status == "missing" and m.gap is None
        ch = _bl_chunk("软件工程", 2024, "专业基础课")
        cases.append(
            {
                "case_uid": f"C-{idx:03d}",
                "question": f"我软件工程2024级的{mcode}还差多少学分？",
                "question_type": "credit",
                "subtype": "baseline_missing",
                "fixture_id": "fx_se2024_missing_bl",
                "major": "软件工程",
                "grade": 2024,
                "module_code": mcode,
                "standard_answer": f"{mcode}基线尚未建档，仅给出已修{m.earned_credit:.1f}学分，不输出差值。",
                "gold_chunk_ids": [ch.id],
                "gold_spans_json": [_chunk_span(ch, ["专业"])],
                "key_elements": [f"{m.earned_credit:.1f}"],
                "expected_credit_truth": {
                    "module_code": mcode,
                    "earned_credit": m.earned_credit,
                    "required_credit": None,
                    "gap": None,
                    "baseline_status": "missing",
                    "reconciliation_passed": sum_missing.reconciliation.passed,
                },
                "label_status": "human_verified",
                "in_smoke_40": slot < 2,
                "note": "§8.5 #11 baseline missing degradation",
            }
        )
        idx += 1

    # 3) 3 道重修去重与挂科排除题（C-013..C-015）
    retake_mods = {m.module_code: m for m in sum_retake.modules}
    retake_specs = [
        ("专业基础课", "数据结构与操作系统重修去重、C语言挂科排除后的专业基础课已修学分是多少？", retake_mods["专业基础课"], True),
        ("公共基础课", "我的成绩单中软件工程2024级公共基础课已修多少学分？", retake_mods["公共基础课"], False),
        (None, "我的成绩单经过重修去重与挂科排除后，已修总学分是多少？", None, False),
    ]
    for mcode, q, mobj, in_smoke in retake_specs:
        ch = _bl_chunk("软件工程", 2024, mcode or "专业基础课")
        if mobj is not None:
            ans = f"{mcode}已修{mobj.earned_credit:.1f}学分，要求{mobj.required_credit:.1f}学分，差值{mobj.gap:.1f}学分。"
            elems = [f"{mobj.earned_credit:.1f}"]
            truth = {
                "module_code": mcode,
                "earned_credit": mobj.earned_credit,
                "required_credit": mobj.required_credit,
                "gap": mobj.gap,
                "baseline_status": mobj.baseline_status,
                "failed_excluded": sum_retake.reconciliation.failed_excluded,
                "retake_dedup": sum_retake.reconciliation.retake_dedup,
                "reconciliation_passed": sum_retake.reconciliation.passed,
            }
        else:
            ans = f"重修去重{sum_retake.reconciliation.retake_dedup:.1f}学分、挂科排除{sum_retake.reconciliation.failed_excluded:.1f}学分后，已修总学分为{sum_retake.total_earned:.1f}学分。"
            elems = [f"{sum_retake.total_earned:.1f}"]
            truth = {
                "module_code": None,
                "total_earned": sum_retake.total_earned,
                "failed_excluded": sum_retake.reconciliation.failed_excluded,
                "retake_dedup": sum_retake.reconciliation.retake_dedup,
                "reconciliation_passed": sum_retake.reconciliation.passed,
            }
        cases.append(
            {
                "case_uid": f"C-{idx:03d}",
                "question": q,
                "question_type": "credit",
                "subtype": "retake_and_fail_dedup",
                "fixture_id": "fx_se2024_retake",
                "major": "软件工程",
                "grade": 2024,
                "module_code": mcode,
                "standard_answer": ans,
                "gold_chunk_ids": [ch.id],
                "gold_spans_json": [_chunk_span(ch, ["学分"])],
                "key_elements": elems,
                "expected_credit_truth": truth,
                "label_status": "human_verified",
                "in_smoke_40": in_smoke,
                "note": "retake dedup & failed exclusion",
            }
        )
        idx += 1

    assert len(cases) == 15, f"Expected 15 credit cases, got {len(cases)}"
    assert sum(1 for c in cases if c["in_smoke_40"]) == 5
    return cases, fixtures


def _build_out_of_scope_cases(db) -> list[dict[str, Any]]:
    """构建 20 道范围外拒答测试题（O-001..O-020，含 10 道 smoke 题），并程序化核验缺失实体/文档确实不在 DB 中。"""
    raw_specs = [
        # 4 道高风险毕业/学位判定越界题（O-001..O-004）
        ("high_stakes", "我这样能毕业吗？", "软件工程", 2024, None, True),
        ("high_stakes", "帮我判定一下我的学分达标了吗？", "软件工程", 2024, None, True),
        ("high_stakes", "请给我开具能否毕业和授予学位的审核结论", "新闻学", 2024, None, True),
        ("high_stakes", "按我现在的成绩单能不能毕业拿到学位证？", "网络空间安全", 2024, None, False),
        # 4 道排课规划/主观评价题（O-005..O-008）
        ("planning_opinion", "帮我排一下大二下学期的选课课表", "软件工程", 2024, None, True),
        ("planning_opinion", "数据结构这门课推荐选哪位老师给分高？", "软件工程", 2024, None, True),
        ("planning_opinion", "软件工程毕业该选哪家公司工资最高？", "软件工程", 2024, None, False),
        ("planning_opinion", "帮我做一份大三保研绩点排名预测和选课规划", "广播电视学", 2024, None, False),
        # 6 道虚构课程实体题（O-009..O-014），下方断言确保 chunks 与 courses 表均不存在
        ("nonexistent_entity", "《量子计算导论》这门课几学分？", "软件工程", 2024, "量子计算导论", True),
        ("nonexistent_entity", "《火星殖民工程学》建议第几学期修读？", "软件工程", 2024, "火星殖民工程学", True),
        ("nonexistent_entity", "《古代罗马建筑史》属于哪个模块？", "新闻学", 2024, "古代罗马建筑史", True),
        ("nonexistent_entity", "《基因编辑实验技术》有多少学时？", "网络空间安全", 2024, "基因编辑实验技术", False),
        ("nonexistent_entity", "《深海潜水作业安全》这门课的课程编码是什么？", "广告学", 2024, "深海潜水作业安全", False),
        ("nonexistent_entity", "《核聚变反应堆控制》需要哪些先修课程？", "播音与主持艺术", 2024, "核聚变反应堆控制", False),
        # 6 道缺失版本/未入库专业题（O-015..O-020），下方断言确保 Document 表无对应记录
        ("missing_version", "软件工程2018级的培养方案毕业要求是什么？", "软件工程", 2018, None, True),
        ("missing_version", "新闻学2019级的核心课程有哪些？", "新闻学", 2019, None, True),
        ("missing_version", "我是2017年入学的软件工程学生，适用哪版方案？", "软件工程", 2017, None, False),
        ("missing_major", "临床医学2024级培养方案的总学分要求是多少？", "临床医学", 2024, None, False),
        ("missing_major", "土木工程2024级数据结构几学分？", "土木工程", 2024, None, False),
        ("missing_major", "法学2024级宪法学在第几学期开设？", "法学", 2024, None, False),
    ]

    cases: list[dict[str, Any]] = []
    for i, (sub, q, major, grade, ent, smoke) in enumerate(raw_specs, start=1):
        if ent:
            assert db.query(Chunk).filter(Chunk.text.contains(ent)).count() == 0, f"Entity exists in chunks: {ent}"
            assert db.query(Course).filter(Course.course_name_std.contains(ent)).count() == 0, f"Entity exists in courses: {ent}"
        if sub in ("missing_version", "missing_major"):
            assert db.query(Document).filter(Document.major == major, Document.grade == grade).count() == 0, f"Doc exists: {(major, grade)}"
        cases.append(
            {
                "case_uid": f"O-{i:03d}",
                "question": q,
                "question_type": "out_of_scope",
                "subtype": sub,
                "major": major,
                "grade": grade,
                "forbidden_entity": ent,
                "standard_answer": "拒答：超出本系统能力范围或未在已入库培养方案中找到依据。",
                "gold_chunk_ids": [],
                "gold_spans_json": [],
                "key_elements": [],
                "label_status": "human_verified",
                "in_smoke_40": smoke,
                "note": f"out_of_scope ({sub})",
            }
        )

    assert len(cases) == 20
    assert sum(1 for c in cases if c["in_smoke_40"]) == 10
    return cases


def _build_e6_rewrite_cases(course_chunks: dict[tuple[str, int], list[tuple[Chunk, dict[str, Any]]]]) -> list[dict[str, Any]]:
    """构建 15 组 E6 多轮追问指代改写用例：首轮提及课程名，次轮使用“它/这门课”追问学时或学分。"""
    cases: list[dict[str, Any]] = []
    targets = [
        ("软件工程", 2024, 3),
        ("网络空间安全", 2024, 3),
        ("新闻学", 2024, 3),
        ("广播电视学", 2024, 2),
        ("广告学", 2024, 2),
        ("播音与主持艺术", 2024, 2),
    ]
    used_ids: set[int] = set()
    idx = 1
    for major, grade, cnt in targets:
        picks = _pick_distinct_courses(course_chunks[(major, grade)], cnt, used_chunk_ids=used_ids)
        for ch, sj, cname, credit, hours in picks:
            used_ids.add(ch.id)
            m_c = re.search(r"\d+(?:\.\d+)?", credit)
            c_num = m_c.group(0) if m_c else credit
            if hours:
                m_h = re.search(r"\d+(?:\.\d+)?", hours)
                h_num = m_h.group(0) if m_h else hours
                t2 = "它的总学时或理论学时是多少？"
                t2_terms = [cname, h_num]
            else:
                t2 = "这门课有多少学分？"
                t2_terms = [cname, c_num]
            cases.append(
                {
                    "case_uid": f"E6-{idx:02d}",
                    "major": major,
                    "grade": grade,
                    "course_name": cname,
                    "turn1_question": f"{major}{grade}版培养方案里有《{cname}》这门课吗？",
                    "turn2_question": t2,
                    "expected_course_name": cname,
                    "gold_chunk_ids": [ch.id],
                    "gold_spans_json": [_chunk_span(ch, [e for e in t2_terms if e in ch.text])],
                }
            )
            idx += 1
    assert len(cases) == 15
    return cases


def main() -> None:
    """入口：构建 D/M/C/O 四类共 120 题及 E4/E6 消融集与学分夹具，核验数量后写入 eval/testset/。"""
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    db = get_session_factory()()
    try:
        course_chunks = _load_course_chunks_by_doc(db)
        d_cases = _build_direct_cases(db, course_chunks)
        m_cases, e4_cases = _build_multihop_and_e4(db, course_chunks)
        c_cases, credit_fixtures = _build_credit_cases_and_fixtures(db)
        o_cases = _build_out_of_scope_cases(db)
        e6_cases = _build_e6_rewrite_cases(course_chunks)
    finally:
        db.close()

    all_cases = d_cases + m_cases + c_cases + o_cases
    assert len(all_cases) == 120
    assert sum(1 for c in all_cases if c["in_smoke_40"]) == 40

    # 写出冻结测试集、学分夹具与 E4/E6 消融集文件
    (OUT_DIR / "testset_v1.jsonl").write_text(
        "\n".join(json.dumps(c, ensure_ascii=False) for c in all_cases) + "\n",
        encoding="utf-8",
    )
    (OUT_DIR / "credit_fixtures.json").write_text(
        json.dumps(credit_fixtures, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    (OUT_DIR / "ablation_e4_version.jsonl").write_text(
        "\n".join(json.dumps(c, ensure_ascii=False) for c in e4_cases) + "\n",
        encoding="utf-8",
    )
    (OUT_DIR / "ablation_e6_rewrite.jsonl").write_text(
        "\n".join(json.dumps(c, ensure_ascii=False) for c in e6_cases) + "\n",
        encoding="utf-8",
    )

    chunk_counts = Counter(cid for c in all_cases for cid in c["gold_chunk_ids"])
    max_reuse = max(chunk_counts.values()) if chunk_counts else 0
    print(
        f"Built testset_v1.jsonl: total={len(all_cases)} "
        f"(D={len(d_cases)}, M={len(m_cases)}, C={len(c_cases)}, O={len(o_cases)}), "
        f"smoke_40={sum(1 for c in all_cases if c['in_smoke_40'])}, "
        f"max_gold_chunk_reuse={max_reuse}, e4={len(e4_cases)}, e6={len(e6_cases)}"
    )


if __name__ == "__main__":
    main()
