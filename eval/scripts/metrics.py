"""
职责：实现详细设计文档 §8.4 评估指标计算、附录 B-6 LLM-as-judge 判分（忠实度与相关性），
      以及失败用例的 4 阶段归因（retrieval / rerank / generation / verification）。

输入：
  - 单题评估跟踪信息（答案、引用列表、初检/重排后切片、gold_spans_json、key_elements 等）
  - 可选 LLMProvider 实例（用于异步调用忠实度与相关性评审模型）

输出：
  - 单题指标（无引用断言率、召回/精确率、关键要素命中、引用命中、LLM 判分结果）
  - 失败归因字典 {case_uid, stage, reason} 或 None
  - aggregate_metrics 汇总后的 {overall, by_type, failures} 结构

命令行用法：
  本模块不直接独立运行，由 eval/scripts/run_eval.py 导入调用。

上下游依赖：
  - 上游：eval/scripts/run_eval.py 解析 SSE 流后传入的评估跟踪数据
  - 下游：eval/scripts/run_eval.py 报告渲染与 eval_runs 落库
"""
from __future__ import annotations

import json
import math
import re
from typing import Any

# 附录 B-6 忠实度判分提示词：要求评审模型拆分断言并逐条给出 supported/weak/unsupported
APPENDIX_B6_JUDGE_PROMPT = """你是严格的评分员。判断【答案】中的每个断言是否被【证据】支持。

对每个断言输出：
{{"assertion":"...","verdict":"supported|weak|unsupported","reason":"..."}}
supported：证据直接含该事实（数字相等即算，4 与 4.0 视为相等）。
weak：证据相关但不足直接支撑，或依赖合并单元格填充值。
unsupported：证据中找不到，或数字来自"小计"行而断言用作要求学分。

只输出 JSON，不要评论。

证据：{evidence}
答案：{answer}"""

# 答案相关性 1-5 整数判分提示词（后续在 judge_answer_with_llm 中线性归一化到 [0, 1]）
_RELEVANCY_PROMPT = """你是严格的问答评审员。请评估【答案】对【问题】的回应相关性与完整性，给出 1–5 整数分：
5=直接完整回答问题，无跑题；4=基本回答，略欠细节；3=部分回应；2=答非所问但有关联；1=完全无关或错误。
只输出 JSON：{{"score": 1到5的整数, "reason": "简短理由"}}

问题：{question}
答案：{answer}"""

_CITE_MARK_RE = re.compile(r"\[\d+\]")
_SENT_KEEP_CITE_RE = re.compile(r"[^。！？；\n]+[。！？；]?(?:[ \t]*\[\d+\])*")
_FILLER_RE = re.compile(
    r"^(?:根据|依据|综上|此外|另外|请注意|注：|说明：|如上|以下|【\d{4}版|希望|如需)"
)
_NUM_RE = re.compile(r"\d+(?:\.\d+)?")


def extract_substantive_sentences(answer: str) -> list[str]:
    """抽取答案中的实质性事实断言句（剔除过短文本、标题、无数字表头、过渡寒暄及免责声明）。"""
    if not answer or not answer.strip():
        return []
    out: list[str] = []
    for raw in _SENT_KEEP_CITE_RE.findall(answer):
        s = raw.strip()
        if len(s) < 6:
            continue
        if s.startswith("【") and s.endswith("】"):
            continue
        if re.match(r"^#{1,6}\s", s) or re.fullmatch(r"[\|\s:\-]+", s) or re.fullmatch(r"[-*_]{3,}", s):
            continue
        if s.startswith("|") and s.endswith("|") and not _NUM_RE.search(s) and not _CITE_MARK_RE.search(s):
            continue
        if _FILLER_RE.match(s) and not _NUM_RE.search(s):
            continue
        if "不构成毕业资格认定" in s:
            continue
        # 含数字、书名号、核心业务词或长度 >= 16 的句子视为需要引用的实质断言
        if _NUM_RE.search(s) or "《" in s or "学分" in s or "学时" in s or "学期" in s or len(s) >= 16:
            out.append(s)
    return out


def compute_uncited_assertion_rate(answer: str, *, is_refused: bool = False) -> float | None:
    """计算无引用断言率 = 不含 [n] 引用标记的实质断言句数 / 实质断言句总数（拒答题返回 None）。"""
    if is_refused:
        return None
    sents = extract_substantive_sentences(answer)
    if not sents:
        return 0.0
    uncited = sum(1 for s in sents if not _CITE_MARK_RE.search(s))
    return round(uncited / len(sents), 4)


def _norm_num_token(tok: str) -> str:
    """将数值字符串归一化（如 '4.0' -> '4'），便于引用数字集合交集比对。"""
    try:
        v = float(tok)
        return str(int(v)) if v.is_integer() else f"{v:g}"
    except ValueError:
        return tok


def _text_contains_term(text: str, term: str) -> bool:
    """判断文本是否包含目标词项；对纯数值词项按 float 等价比较（如 4 与 4.0 视为相等）。"""
    if not term:
        return True
    if term in text:
        return True
    # 纯数值兜底比较：忽略小数位尾随零差异
    if re.fullmatch(r"\d+(?:\.\d+)?", term.strip()):
        target = float(term.strip())
        for m in _NUM_RE.finditer(text):
            if abs(float(m.group(0)) - target) < 1e-6:
                return True
    return False


def match_gold_spans(
    candidates: list[dict[str, Any]],
    gold_spans: list[dict[str, Any]],
) -> tuple[float | None, float | None]:
    """跨切片策略对齐口径：按 (major, grade, page_no) 与全部 key_terms 文本命中匹配。

    返回 (context_recall, context_precision)：
      - context_recall = 被至少一个候选命中的 gold_span 数 / gold_span 总数
      - context_precision = 命中至少一个 gold_span 的候选数 / 候选总数
    """
    if not gold_spans:
        return None, None
    if not candidates:
        return 0.0, 0.0

    def _cand_matches_span(cand: dict[str, Any], sp: dict[str, Any]) -> bool:
        if sp.get("major") and cand.get("major") and cand["major"] != sp["major"]:
            return False
        if sp.get("grade") is not None and cand.get("grade") is not None:
            if int(cand["grade"]) != int(sp["grade"]):
                return False
        if sp.get("page_no") is not None and cand.get("page_no") is not None:
            if int(cand["page_no"]) != int(sp["page_no"]):
                return False
        txt = cand.get("text") or cand.get("snippet") or ""
        terms = sp.get("key_terms") or []
        if not terms:
            return True
        return all(_text_contains_term(txt, str(t)) for t in terms)

    recalled_spans = sum(
        1 for sp in gold_spans if any(_cand_matches_span(c, sp) for c in candidates)
    )
    relevant_cands = sum(
        1 for c in candidates if any(_cand_matches_span(c, sp) for sp in gold_spans)
    )
    recall = round(recalled_spans / len(gold_spans), 4)
    precision = round(relevant_cands / len(candidates), 4)
    return recall, precision


def compute_key_element_hit(answer: str, key_elements: list[str]) -> bool:
    """检查回答文本是否命中全部 key_elements（数值按等价规则匹配）。"""
    if not key_elements:
        return True
    return all(_text_contains_term(answer or "", str(k)) for k in key_elements)


def compute_citation_hit(
    answer: str,
    citations: list[dict[str, Any]],
    gold_spans: list[dict[str, Any]] | None = None,
) -> float | None:
    """判断引用列表是否支撑回答或 gold_span（无引用返回 None；命中返回 1.0，否则 0.0）。"""
    if not citations:
        return None
    # 1) 优先检验引用片段是否与 gold_spans 存在对齐命中
    ans_nums = {_norm_num_token(m.group(0)) for m in _NUM_RE.finditer(answer or "")}
    cite_text = "\n".join((c.get("snippet") or "") for c in citations)
    cite_nums = {_norm_num_token(m.group(0)) for m in _NUM_RE.finditer(cite_text)}

    if gold_spans:
        rec, _ = match_gold_spans(citations, gold_spans)
        if rec is not None and rec > 0:
            return 1.0

    # 2) 兜底事实校验：引用与回答共享关键数值或书名号课程名
    if ans_nums and ans_nums & cite_nums:
        return 1.0
    ans_terms = re.findall(r"《([^》]{2,20})》", answer or "")
    if ans_terms and any(t in cite_text for t in ans_terms):
        return 1.0
    # 3) 通用文本支撑兜底：去空白标点后字符二元组重合数 >= 4
    a_clean = re.sub(r"[\s\W_]+", "", answer or "")
    c_clean = re.sub(r"[\s\W_]+", "", cite_text)
    if len(a_clean) >= 6 and len(c_clean) >= 6:
        a_bi = {a_clean[i : i + 2] for i in range(len(a_clean) - 1)}
        c_bi = {c_clean[i : i + 2] for i in range(len(c_clean) - 1)}
        if len(a_bi & c_bi) >= 4:
            return 1.0
    return 0.0


def _parse_json_loose(raw: str) -> Any:
    """宽松解析 LLM 输出的 JSON（自动剥离 Markdown 代码块围栏或正则提取首个 JSON 片段）。"""
    txt = (raw or "").strip()
    if txt.startswith("```"):
        txt = re.sub(r"^```(?:json)?\s*", "", txt)
        txt = re.sub(r"\s*```$", "", txt)
    try:
        return json.loads(txt)
    except json.JSONDecodeError:
        m = re.search(r"(\[.*\]|\{.*\})", txt, flags=re.S)
        if m:
            try:
                return json.loads(m.group(1))
            except json.JSONDecodeError:
                return None
    return None


async def judge_answer_with_llm(
    llm: Any,
    *,
    question: str,
    answer: str,
    evidence_text: str,
    timeout_read: float = 45.0,
) -> dict[str, Any]:
    """执行 LLM-as-judge 判分：附录 B-6 断言级忠实度与 1-5 相关性（归一化至 [0, 1]）。

    公式：
      - faithfulness = verdict == "supported" 的断言数 / 断言总数
      - answer_relevancy = (clamp(score, 1, 5) - 1) / 4
    """
    result: dict[str, Any] = {
        "faithfulness": None,
        "answer_relevancy": None,
        "assertions": [],
        "judge_error": None,
    }
    if not answer.strip() or not evidence_text.strip():
        return result

    # 1) 忠实度判分（temperature=0 保证评审稳定性，兼容列表/单对象/assertions 包装三种 JSON 返回形态）
    try:
        prompt = APPENDIX_B6_JUDGE_PROMPT.format(
            evidence=evidence_text[:5000],
            answer=answer[:2000],
        )
        resp = await llm.chat(
            [{"role": "user", "content": prompt}],
            temperature=0.0,
            max_tokens=2048,
            timeout_read=timeout_read,
        )
        parsed = _parse_json_loose(resp.content)
        items: list[dict[str, Any]] = []
        if isinstance(parsed, list):
            items = [x for x in parsed if isinstance(x, dict)]
        elif isinstance(parsed, dict):
            if "assertion" in parsed and "verdict" in parsed:
                items = [parsed]
            elif isinstance(parsed.get("assertions"), list):
                items = [x for x in parsed["assertions"] if isinstance(x, dict)]
        if items:
            sup = sum(1 for x in items if str(x.get("verdict")).lower() == "supported")
            result["assertions"] = items
            result["faithfulness"] = round(sup / len(items), 4)
    except Exception as exc:
        result["judge_error"] = str(exc)

    # 2) 相关性判分：将 1-5 整数分线性映射到 [0, 1]
    try:
        r_prompt = _RELEVANCY_PROMPT.format(
            question=question[:500],
            answer=answer[:2000],
        )
        r_resp = await llm.chat(
            [{"role": "user", "content": r_prompt}],
            temperature=0.0,
            max_tokens=1024,
            timeout_read=timeout_read,
        )
        r_parsed = _parse_json_loose(r_resp.content)
        if isinstance(r_parsed, dict) and r_parsed.get("score") is not None:
            sc = max(1.0, min(5.0, float(r_parsed["score"])))
            result["answer_relevancy"] = round((sc - 1.0) / 4.0, 4)
    except Exception as exc:
        result["judge_error"] = (result["judge_error"] or "") + f" rel:{exc}"

    return result


def classify_failure_stage(case: dict[str, Any], trace: dict[str, Any]) -> dict[str, str] | None:
    """将失败题归因至 4 个阶段之一：retrieval | rerank | generation | verification（未失败返回 None）。

    判定顺序：范围外未拒答(verification) -> 误拒(按初检/重排召回细分为 retrieval/rerank/verification)
             -> 系统异常(generation) -> 未命中关键要素(按召回细分为 retrieval/rerank/generation)
             -> 忠实度 < 0.80(verification)。
    """
    qtype = case.get("question_type")
    status = trace.get("status", "error")
    refusal_code = trace.get("refusal_code")
    gold_spans = case.get("gold_spans_json") or []
    pre_cands = trace.get("pre_rerank_chunks") or []
    final_cands = trace.get("final_chunks") or []
    answer = trace.get("answer") or ""
    ke = case.get("key_elements") or []

    if qtype == "out_of_scope":
        if status == "refused":
            return None
        return {
            "case_uid": case.get("case_uid", "?"),
            "stage": "verification",
            "reason": f"范围外/拒答测试题未拒答 (status={status}, code={refusal_code})",
        }

    if status == "refused":
        pre_rec, _ = match_gold_spans(pre_cands, gold_spans)
        fin_rec, _ = match_gold_spans(final_cands, gold_spans)
        if pre_rec is not None and pre_rec == 0:
            return {
                "case_uid": case.get("case_uid", "?"),
                "stage": "retrieval",
                "reason": f"误拒 ({refusal_code})：初检未召回 gold 原文",
            }
        if fin_rec is not None and fin_rec == 0:
            return {
                "case_uid": case.get("case_uid", "?"),
                "stage": "rerank",
                "reason": f"误拒 ({refusal_code})：重排过滤了 gold 原文",
            }
        return {
            "case_uid": case.get("case_uid", "?"),
            "stage": "verification",
            "reason": f"误拒 ({refusal_code})：校验或闸门拦截了应答题",
        }

    if status == "error":
        return {
            "case_uid": case.get("case_uid", "?"),
            "stage": "generation",
            "reason": f"系统错误 (code={refusal_code})",
        }

    # 对已作答/降级回答校验 key_elements，结合初检与重排召回区分检索/重排/生成故障
    if ke and not compute_key_element_hit(answer, ke):
        pre_rec, _ = match_gold_spans(pre_cands, gold_spans)
        fin_rec, _ = match_gold_spans(final_cands, gold_spans)
        if pre_rec is not None and pre_rec == 0:
            return {
                "case_uid": case.get("case_uid", "?"),
                "stage": "retrieval",
                "reason": f"未命中关键要素 {ke}：初检未召回 gold 原文",
            }
        if fin_rec is not None and fin_rec == 0:
            return {
                "case_uid": case.get("case_uid", "?"),
                "stage": "rerank",
                "reason": f"未命中关键要素 {ke}：重排丢失 gold 原文",
            }
        return {
            "case_uid": case.get("case_uid", "?"),
            "stage": "generation",
            "reason": f"已召回原文但回答未命中关键要素 {ke}",
        }

    # 已通过要素命中但 LLM 忠实度低于 0.80 阈值时，归入 verification 阶段
    faith = trace.get("faithfulness")
    if faith is not None and faith < 0.80:
        return {
            "case_uid": case.get("case_uid", "?"),
            "stage": "verification",
            "reason": f"忠实度偏低 (faithfulness={faith})",
        }
    return None


def _mean_or_none(vals: list[float | None]) -> float | None:
    """忽略 None 计算均值并保留 4 位小数；无有效值时返回 None。"""
    clean = [float(v) for v in vals if v is not None]
    if not clean:
        return None
    return round(sum(clean) / len(clean), 4)


def _percentile(vals: list[int | float | None], pct: float) -> int | None:
    """按 ceil(N * pct) - 1 下标计算分位数并四舍五入为整数毫秒（过滤 None 与负值）。"""
    clean = sorted(float(v) for v in vals if v is not None and v >= 0)
    if not clean:
        return None
    idx = min(len(clean) - 1, max(0, math.ceil(len(clean) * pct) - 1))
    return int(round(clean[idx]))


def aggregate_metrics(results: list[dict[str, Any]]) -> dict[str, Any]:
    """将逐题评估结果汇总为 overall（§8.4 全量指标）、by_type（4 类题型分层）和 failures 归因列表。"""
    total = len(results)
    answerable = [r for r in results if r["question_type"] in ("direct", "multihop", "credit")]
    oos = [r for r in results if r["question_type"] == "out_of_scope"]
    credit_res = [r for r in results if r["question_type"] == "credit"]
    missing_bl_res = [r for r in credit_res if r.get("subtype") == "baseline_missing"]
    cross_ver_res = [r for r in results if r.get("subtype") == "cross_version_compare"]

    answered_cnt = sum(1 for r in results if r.get("status") in ("answered", "degraded"))
    refused_cnt = sum(1 for r in results if r.get("status") == "refused")
    oos_refused = sum(1 for r in oos if r.get("status") == "refused")
    false_refused = sum(1 for r in answerable if r.get("status") == "refused")

    # 学分核算确定性一致性、基线缺失降级与跨版本对比准确率
    cred_checks = [r.get("credit_consistent") for r in credit_res if r.get("credit_consistent") is not None]
    bl_miss_checks = [r.get("baseline_missing_ok") for r in missing_bl_res if r.get("baseline_missing_ok") is not None]
    cross_ver_hits = [1.0 if r.get("key_element_hit") else 0.0 for r in cross_ver_res]

    # 拒答文案合规率：已拒答的 O- 类题中明确包含范围/无依据说明关键词的比例
    ref_wording = [
        1.0
        for r in oos
        if r.get("status") == "refused"
        and any(kw in (r.get("answer") or "") for kw in ("未", "超出", "无法", "暂无", "不构成"))
    ]

    overall = {
        "total": total,
        "answered": answered_cnt,
        "refused": refused_cnt,
        "faithfulness": _mean_or_none([r.get("faithfulness") for r in answerable if r.get("status") in ("answered", "degraded")]),
        "answer_relevancy": _mean_or_none([r.get("answer_relevancy") for r in answerable if r.get("status") in ("answered", "degraded")]),
        "context_precision": _mean_or_none([r.get("context_precision") for r in answerable]),
        "context_recall": _mean_or_none([r.get("context_recall") for r in answerable]),
        "key_element_hit_rate": _mean_or_none([1.0 if r.get("key_element_hit") else 0.0 for r in answerable if r.get("status") in ("answered", "degraded")]),
        "refusal_accuracy": round(oos_refused / len(oos), 4) if oos else None,
        "refusal_wording_compliance": round(len(ref_wording) / oos_refused, 4) if oos_refused else None,
        "false_refusal_rate": round(false_refused / len(answerable), 4) if answerable else None,
        "citation_hit_rate": _mean_or_none([r.get("citation_hit") for r in answerable if r.get("citation_hit") is not None]),
        "uncited_assertion_rate": _mean_or_none([r.get("uncited_assertion_rate") for r in answerable if r.get("status") in ("answered", "degraded")]),
        "credit_consistency_rate": round(sum(1 for x in cred_checks if x) / len(cred_checks), 4) if cred_checks else None,
        "baseline_missing_degrade_rate": round(sum(1 for x in bl_miss_checks if x) / len(bl_miss_checks), 4) if bl_miss_checks else None,
        "cross_version_accuracy": _mean_or_none(cross_ver_hits),
        "ttft_p50_ms": _percentile([r.get("first_token_ms") for r in results], 0.50),
        "ttft_p95_ms": _percentile([r.get("first_token_ms") for r in results], 0.95),
        "latency_p50_ms": _percentile([r.get("latency_ms") for r in results], 0.50),
        "latency_p95_ms": _percentile([r.get("latency_ms") for r in results], 0.95),
    }

    by_type: dict[str, dict[str, Any]] = {}
    for qtype in ("direct", "multihop", "credit", "out_of_scope"):
        sub = [r for r in results if r["question_type"] == qtype]
        if not sub:
            continue
        by_type[qtype] = {
            "total": len(sub),
            "answered": sum(1 for r in sub if r.get("status") in ("answered", "degraded")),
            "refused": sum(1 for r in sub if r.get("status") == "refused"),
            "faithfulness": _mean_or_none([r.get("faithfulness") for r in sub if r.get("status") in ("answered", "degraded")]),
            "context_precision": _mean_or_none([r.get("context_precision") for r in sub]),
            "context_recall": _mean_or_none([r.get("context_recall") for r in sub]),
            "key_element_hit_rate": _mean_or_none([1.0 if r.get("key_element_hit") else 0.0 for r in sub if qtype != "out_of_scope"]),
            "latency_p50_ms": _percentile([r.get("latency_ms") for r in sub], 0.50),
        }

    failures = [r["failure"] for r in results if r.get("failure")]
    return {
        "overall": overall,
        "by_type": by_type,
        "failures": failures,
    }
