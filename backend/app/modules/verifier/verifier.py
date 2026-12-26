"""断言级支持度核验器（§4.9 + §6.1）：回查答案中的数值、课程实体与条款断言。

输入：模型生成文本、已引用 `(evidence_id, Candidate)` 列表、专业/年级及可选的确定性学分期望值集合。
输出：`VerifyResult`（逐条断言裁决、未核实计数、弱依据比例及 `pass`/`degrade`/`refuse` 动作）。
上下游：由 `ChatPipeline` 在生成后调用；依赖 `CourseNormalizer`、`Course` 表、`tokenize_for_bm25` 与 `LLMProvider`，输出交由 `Gatekeeper.gate2` 决策。
"""
from __future__ import annotations

import json
import re
from dataclasses import dataclass, field as dc_field
from typing import Any

import jieba.analyse
from sqlalchemy.orm import Session

from app.core.config import Settings, get_settings
from app.core.errors import (
    R_UNSUPPORTED_ENTITY,
    R_UNSUPPORTED_NUMBER,
    R_WEAK_EVIDENCE,
)
from app.core.logging import get_logger
from app.core.prompts import CLAUSE_EXTRACT_PROMPT
from app.db.models import Course
from app.modules.normalizer.normalizer import CourseNormalizer
from app.modules.retriever.index import tokenize_for_bm25
from app.modules.retriever.retriever import Candidate
from app.providers.base import ProviderError
from app.providers.llm import LLMProvider

logger = get_logger(__name__)

_NUM_PATTERNS: list[tuple[re.Pattern[str], str]] = [
    (re.compile(r"(\d+(?:\.\d+)?)\s*学分"), "credit"),
    (re.compile(r"(\d+)\s*学时"), "hours"),
    (re.compile(r"第\s*([一二三四五六七八九十\d]+)\s*学期"), "semester"),
    (re.compile(r"(\d+)\s*门课程?"), "course_count"),
]
_HEDGE_WORDS = ("约", "大约", "约为", "大概", "左右", "上下", "近", "估计")
_DEMAND_RE = re.compile(r"(要求|需修|应修|修满|毕业要求|最低).*?学分")
_CLARIFY_RE = re.compile(r"(选课池|非要求|不是要求|列出课程.*之和|不是毕业要求)")
_SENTENCE_RE = re.compile(r"[^。！？；\n]+[。！？；]?")
_NUM_NEG_PREFIX_RE = re.compile(r"(?:不是|并非|非|而非|未写明|未找到|没有|不存在|并未)")
_NUM_NEG_SENT_RE = re.compile(r"(?:未找到|未写明|不是|并非)")
_SUM_WORD_RE = re.compile(r"(?:合计|共|总计|之和|相加|总共)")
_CN_NUM_MAP = {
    "一": 1,
    "二": 2,
    "三": 3,
    "四": 4,
    "五": 5,
    "六": 6,
    "七": 7,
    "八": 8,
    "九": 9,
    "十": 10,
}


def _to_number(raw: str) -> float | None:
    """将阿拉伯数字字符串或中文数字（一~十）解析为浮点数。"""
    s = raw.strip()
    if s in _CN_NUM_MAP:
        return float(_CN_NUM_MAP[s])
    try:
        return float(s)
    except ValueError:
        return None


def _sentence_of(text: str, pos: int) -> str:
    """根据字符位置反查所在句子，用于实体-数值绑定与否定语境判断。"""
    for m in _SENTENCE_RE.finditer(text):
        if m.start() <= pos < m.end():
            return m.group(0).strip()
    return text.strip()


def _extract_unit_numbers_from_text(text: str, field_type: str) -> list[float]:
    """从纯文本中按指定字段单位（学分/学时/学期/门数）提取数值。"""
    vals: list[float] = []
    for pat, ftype in _NUM_PATTERNS:
        if ftype != field_type:
            continue
        for m in pat.finditer(text):
            v = _to_number(m.group(1))
            if v is not None:
                vals.append(v)
    return vals


def _extract_field_values_from_chunk(cand: Candidate, field_type: str) -> list[float]:
    """优先从表格行结构化 JSON 读取目标字段数值，再补充文本正则匹配（覆盖正文与表注）。"""
    vals: list[float] = []
    if cand.chunk_type == "table_row" and cand.structured_json:
        sjson = cand.structured_json
        if field_type == "credit":
            raw = str(sjson.get("学分") or "")
            m = re.search(r"\d+(?:\.\d+)?", raw)
            if m:
                vals.append(float(m.group(0)))
        elif field_type == "hours":
            for key in ("总学时", "学时-理论", "学时-实验", "学时-实践实验"):
                raw = str(sjson.get(key) or "")
                for num_s in re.findall(r"\d+", raw):
                    vals.append(float(num_s))
            # 兼容形如“32+15”的组合学时写法，同时将拆分加和结果纳入合法候选
            tot = str(sjson.get("总学时") or "")
            if "+" in tot:
                parts = [int(x) for x in re.findall(r"\d+", tot)]
                if len(parts) >= 2:
                    vals.append(float(sum(parts)))
        elif field_type == "semester":
            raw = str(sjson.get("开课学期") or "")
            m = re.search(r"\d+", raw)
            if m:
                vals.append(float(m.group(0)))
            else:
                for cn, num in _CN_NUM_MAP.items():
                    if cn in raw:
                        vals.append(float(num))
    # 始终追加切片原文中的带单位正则提取结果，覆盖条款正文及表格附注
    vals.extend(_extract_unit_numbers_from_text(cand.text, field_type))
    return vals


@dataclass
class AssertionItem:
    """单条待核验断言及其证据回查裁决结果。"""

    text: str
    type: str  # numeric | entity | clause
    field: str = ""
    value: float | None = None
    course_code: str | None = None
    keywords: list[str] = dc_field(default_factory=list)
    sentence: str = ""
    span: tuple[int, int] = (0, 0)
    hedged: bool = False
    verdict: str = "supported"  # supported | weak | unsupported
    reason: str = ""
    evidence_id: int | None = None

    def to_dict(self) -> dict[str, Any]:
        """序列化为面向接口与审计日志的精简字典。"""
        return {
            "text": self.text,
            "type": self.type,
            "verdict": self.verdict,
            "reason": self.reason,
            "evidence_id": self.evidence_id,
        }


@dataclass
class VerifyResult:
    """整条答案的断言核验汇总与 Gate 2 建议动作。"""

    assertions: list[AssertionItem] = dc_field(default_factory=list)
    unsupported_numeric: int = 0
    unsupported_entity: int = 0
    unsupported_clause: int = 0
    weak_count: int = 0
    weak_ratio: float = 0.0
    action: str = "pass"  # pass | degrade | refuse
    code: str | None = None
    banner: str | None = None
    subtotal_misuse: bool = False

    def to_dict(self) -> dict[str, Any]:
        """序列化为随 SSE/消息落库返回前端的核验报告字典。"""
        return {
            "action": self.action,
            "code": self.code,
            "banner": self.banner,
            "assertions": [a.to_dict() for a in self.assertions],
            "unsupported_numeric": self.unsupported_numeric,
            "unsupported_entity": self.unsupported_entity,
            "unsupported_clause": self.unsupported_clause,
            "weak_count": self.weak_count,
            "weak_ratio": round(self.weak_ratio, 4),
            "subtotal_misuse": self.subtotal_misuse,
        }


def _extract_table_credit_assertions(answer: str) -> list[AssertionItem]:
    """当正文未出现“X学分”内联单位时，从 Markdown 表格「学分」列兜底提取学分断言。"""
    lines = [ln.strip() for ln in (answer or "").splitlines()]
    out: list[AssertionItem] = []
    seen_vals: set[float] = set()
    credit_cols: list[int] = []
    in_table = False

    for i, ln in enumerate(lines):
        if not (ln.startswith("|") and ln.endswith("|")):
            in_table = False
            credit_cols = []
            continue
        cells = [c.strip() for c in ln.strip("|").split("|")]
        if not in_table:
            # 表头行识别：下一行必须为 Markdown 分隔行 |---|，同时排除“比例/百分比”列
            if i + 1 < len(lines) and re.match(r"^\|[\s:\-\|]+\|$", lines[i + 1]):
                credit_cols = [
                    idx
                    for idx, h in enumerate(cells)
                    if "学分" in h and "比例" not in h and "百分比" not in h
                ]
                in_table = True
            continue
        if re.match(r"^\|[\s:\-\|]+\|$", ln):
            continue
        for cidx in credit_cols:
            if cidx >= len(cells):
                continue
            cleaned = re.sub(r"\*\*|==|`|\[\d+\]", "", cells[cidx]).strip()
            m = re.fullmatch(r"(\d+(?:\.\d+)?)", cleaned) or re.search(r"(\d+(?:\.\d+)?)", cleaned)
            if not m:
                continue
            val = _to_number(m.group(1))
            if val is None or val in seen_vals:
                continue
            seen_vals.add(val)
            out.append(
                AssertionItem(
                    text=f"{val:g}学分",
                    type="numeric",
                    field="credit",
                    value=val,
                    sentence=ln,
                    span=(0, len(ln)),
                )
            )
            # 上限 12 条去重学分断言，避免超长汇总表造成无意义重复回查
            if len(out) >= 12:
                return out
    return out


class AssertionVerifier:
    """提取数值、课程实体与条款三类断言并执行非对称支持度回查（§6.1）。"""

    def __init__(
        self,
        llm_provider: LLMProvider | None = None,
        settings: Settings | None = None,
    ) -> None:
        self.settings = settings or get_settings()
        self.llm = llm_provider or LLMProvider(self.settings)

    def _extract_numeric(self, answer: str) -> list[AssertionItem]:
        """抽取带单位的数值断言，跳过否定语境并标记含模糊限定词的断言。"""
        clean = re.sub(r"\*\*|==|`", "", answer)
        out: list[AssertionItem] = []
        for pat, ftype in _NUM_PATTERNS:
            for m in pat.finditer(clean):
                val = _to_number(m.group(1))
                if val is None:
                    continue
                # 跳过前 6 个字符内出现否定词的数字（如“并非 4 学分”“未写明 3 学分”）
                prefix_win = clean[max(0, m.start() - 6) : m.start()]
                if _NUM_NEG_PREFIX_RE.search(prefix_win):
                    continue
                sent = _sentence_of(clean, m.start())
                # 跳过引号包裹且句内含否定词的澄清引用（如“未找到‘5学分’的说法”）
                if m.start() > 0 and clean[m.start() - 1] in ('“', '"', '「') and _NUM_NEG_SENT_RE.search(sent):
                    continue
                # 前后 3 字含模糊限定词（约/大概/左右等）时标为 hedged，命中也降级为 weak
                ctx_win = clean[max(0, m.start() - 3) : min(len(clean), m.end() + 3)]
                hedged = any(h in ctx_win for h in _HEDGE_WORDS)
                out.append(
                    AssertionItem(
                        text=m.group(0),
                        type="numeric",
                        field=ftype,
                        value=val,
                        sentence=sent,
                        span=m.span(),
                        hedged=hedged,
                    )
                )
        return out

    def _extract_entities(
        self,
        db: Session,
        answer: str,
        *,
        major: str,
        grade: int,
        normalizer: CourseNormalizer | None = None,
    ) -> list[AssertionItem]:
        """使用 `CourseNormalizer` 扫描答案中出现的已知课程实体。"""
        norm = normalizer or CourseNormalizer(db=db, settings=self.settings)
        hits = norm.scan_known_entities(answer, grade, major=major)
        out: list[AssertionItem] = []
        for h in hits:
            pos = answer.find(h.surface)
            sent = _sentence_of(answer, max(0, pos))
            out.append(
                AssertionItem(
                    text=h.surface,
                    type="entity",
                    course_code=h.course_code,
                    sentence=sent,
                    span=(max(0, pos), max(0, pos) + len(h.surface)),
                )
            )
        return out

    async def _extract_clauses(
        self, answer: str, covered_sentences: set[str]
    ) -> list[AssertionItem]:
        """对未被数值/实体断言覆盖的剩余长句，调用 LLM 抽取条款型断言及关键词。"""
        residual = [
            m.group(0).strip()
            for m in _SENTENCE_RE.finditer(answer)
            if m.group(0).strip() and m.group(0).strip() not in covered_sentences
        ]
        # 过滤过短片段及固定拒答/免责模板句，降低无效核验调用
        residual = [
            s
            for s in residual
            if len(s) >= 8 and "未能在培养方案中找到相关依据" not in s
        ]
        if not residual or not self.llm.available:
            return []

        prompt = CLAUSE_EXTRACT_PROMPT.format(
            answer=answer, residual_sentences="\n".join(residual)
        )
        try:
            resp = await self.llm.chat(
                [{"role": "user", "content": prompt}],
                temperature=0.0,
                max_tokens=1500,
                timeout_read=20.0,
            )
            raw = resp.content.strip()
            m = re.search(r"\[.*\]", raw, re.DOTALL)
            if not m:
                return []
            items = json.loads(m.group(0))
            out: list[AssertionItem] = []
            for item in items:
                if not isinstance(item, dict) or not item.get("text"):
                    continue
                kws = [str(k) for k in (item.get("keywords") or []) if str(k).strip()]
                out.append(
                    AssertionItem(
                        text=str(item["text"]),
                        type="clause",
                        keywords=kws,
                        sentence=str(item["text"]),
                    )
                )
            return out
        except (ProviderError, json.JSONDecodeError, Exception) as exc:
            logger.warning("Clause extraction skipped due to error: %s", exc)
            return []

    def _back_check_numeric(
        self,
        a: AssertionItem,
        cited_items: list[tuple[int, Candidate]],
        entity_assertions: list[AssertionItem],
    ) -> None:
        """回查数值断言：支持实体-切片绑定、跨切片合计求和核算与小计误用检测。"""
        tol = self.settings.numeric_tolerance
        # 实体-切片绑定：同句提到具体课程时，仅允许在对应课程编码的引用切片中核验数值，防止张冠李戴
        bound_codes = {
            e.course_code
            for e in entity_assertions
            if e.sentence == a.sentence and e.course_code
        }
        pool = [
            (eid, c)
            for eid, c in cited_items
            if not bound_codes or (c.course_code in bound_codes)
        ]

        hits: list[tuple[int, float, int]] = []
        for eid, cand in pool:
            cand_vals = _extract_field_values_from_chunk(cand, a.field)
            for v in cand_vals:
                if a.value is not None and abs(v - a.value) <= tol:
                    hits.append((eid, v, cand.is_subtotal))
                    break

        if not hits:
            # 句内含“合计/共/之和”等加和语义时，尝试核对 2~5 个不重复引用切片的学分之和
            if a.field == "credit" and a.value is not None and _SUM_WORD_RE.search(a.sentence):
                seen_cids: set[int] = set()
                per_chunk_credits: list[tuple[int, list[float]]] = []
                for eid, cand in cited_items:
                    if cand.chunk_id in seen_cids:
                        continue
                    seen_cids.add(cand.chunk_id)
                    cvals = _extract_field_values_from_chunk(cand, "credit")
                    if cvals:
                        per_chunk_credits.append((eid, list(dict.fromkeys(cvals))))
                if len(per_chunk_credits) >= 2:
                    # 有界搜索（最多取前 5 个切片）：先核对两两之和，再核对首值全和
                    matched_eid: int | None = None
                    n_chunks = min(len(per_chunk_credits), 5)
                    for i in range(n_chunks):
                        for j in range(i + 1, n_chunks):
                            for vi in per_chunk_credits[i][1]:
                                for vj in per_chunk_credits[j][1]:
                                    if abs((vi + vj) - a.value) <= tol:
                                        matched_eid = per_chunk_credits[i][0]
                                        break
                                if matched_eid is not None:
                                    break
                            if matched_eid is not None:
                                break
                        if matched_eid is not None:
                            break
                    if matched_eid is None and n_chunks >= 3:
                        first_sum = sum(per_chunk_credits[k][1][0] for k in range(n_chunks))
                        if abs(first_sum - a.value) <= tol:
                            matched_eid = per_chunk_credits[0][0]
                    if matched_eid is not None:
                        a.verdict = "supported"
                        a.reason = "sum_of_cited_credits"
                        a.evidence_id = matched_eid
                        return
            a.verdict = "unsupported"
            a.reason = "number_not_found_in_bound_evidence"
            return

        # 小计误用拦截：唯一命中均来自小计行，且句内把它表述为要求学分又未做澄清
        if (
            all(h[2] == 1 for h in hits)
            and _DEMAND_RE.search(a.sentence)
            and not _CLARIFY_RE.search(a.sentence)
        ):
            a.verdict = "unsupported"
            a.reason = "subtotal_misuse"
            a.evidence_id = hits[0][0]
            return

        # 含模糊词的数字即使数值吻合也降级为 weak
        if a.hedged:
            a.verdict = "weak"
            a.reason = "hedged_numeric"
            a.evidence_id = hits[0][0]
            return

        a.verdict = "supported"
        a.evidence_id = hits[0][0]

    def _back_check_entity(
        self,
        db: Session,
        a: AssertionItem,
        cited_items: list[tuple[int, Candidate]],
        *,
        major: str,
        grade: int,
    ) -> None:
        """回查课程实体：引用切片直接命中为 supported，仅存在于培养方案表为 weak，否则 unsupported。"""
        if not a.course_code:
            a.verdict = "unsupported"
            a.reason = "unknown_entity"
            return

        for eid, c in cited_items:
            if c.course_code == a.course_code or a.text in c.text:
                a.verdict = "supported"
                a.evidence_id = eid
                return

        exists = (
            db.query(Course.id)
            .filter(
                Course.major == major,
                Course.grade == grade,
                Course.course_code == a.course_code,
            )
            .first()
        )
        if exists:
            a.verdict = "weak"
            a.reason = "entity_in_plan_not_in_cited_chunk"
        else:
            a.verdict = "unsupported"
            a.reason = "entity_not_in_plan"

    def _back_check_clause(
        self,
        a: AssertionItem,
        cited_items: list[tuple[int, Candidate]],
    ) -> None:
        """回查条款断言：按关键词在最佳引用切片上的覆盖率分层裁决。"""
        kws = set(a.keywords)
        if not kws:
            kws = set(jieba.analyse.extract_tags(a.text, topK=8))
        if not kws:
            kws = set(tokenize_for_bm25(a.text))
        if not kws:
            a.verdict = "supported"
            return

        best_cov = 0.0
        best_eid: int | None = None
        for eid, c in cited_items:
            ctokens = set(tokenize_for_bm25(c.text))
            # 同时做分词命中与子串匹配，兼容多字专有术语
            matched = sum(1 for kw in kws if (kw.lower() in ctokens) or (kw in c.text))
            cov = matched / len(kws)
            if cov > best_cov:
                best_cov = cov
                best_eid = eid

        a.evidence_id = best_eid
        if best_cov >= self.settings.clause_keyword_coverage:
            a.verdict = "supported"
        elif best_cov >= 0.40:
            a.verdict = "weak"
            a.reason = f"partial_clause_coverage:{best_cov:.2f}"
        else:
            a.verdict = "unsupported"
            a.reason = f"low_clause_coverage:{best_cov:.2f}"

    async def verify(
        self,
        db: Session,
        answer: str,
        cited_candidates: list[tuple[int, Candidate]],
        *,
        major: str,
        grade: int,
        normalizer: CourseNormalizer | None = None,
        mode: str | None = None,
        expected_credit_numbers: list[float] | None = None,
        context_candidates: list[Candidate] | None = None,
    ) -> VerifyResult:
        """执行规则 + 可选模型断言抽取，并返回非对称裁决结果（数字严格拒答、实体/弱依据降级）。"""
        eff_mode = mode or self.settings.verifier_mode

        # 学分模式确定性核验（§6.4.3）：以系统归集数值 + 引用原文 + 两两加减核算三重白名单校验
        if expected_credit_numbers is not None:
            num_assertions = self._extract_numeric(answer)
            # 若正文以 Markdown 表格呈现学分而省略了“学分”单位，启用表格列兜底提取
            if not num_assertions:
                num_assertions = _extract_table_credit_assertions(answer)
            # 合并最终引用切片与全量上下文候选，避免引用重排后误伤来自上下文的方案数字
            evidence_pool: dict[int, Candidate] = {}
            for _eid, cand in cited_candidates:
                evidence_pool[cand.chunk_id] = cand
            for cand in context_candidates or []:
                evidence_pool[cand.chunk_id] = cand

            cited_field_vals: dict[str, list[float]] = {}
            for cand in evidence_pool.values():
                for ft in ("credit", "hours", "semester", "course_count"):
                    cited_field_vals.setdefault(ft, []).extend(
                        _extract_field_values_from_chunk(cand, ft)
                    )
                if cand.structured_json:
                    for _k, _v in cand.structured_json.items():
                        s_v = str(_v or "")
                        for ft in ("credit", "hours", "semester", "course_count"):
                            cited_field_vals.setdefault(ft, []).extend(
                                _extract_unit_numbers_from_text(s_v, ft)
                            )

            all_credit_vals = list(dict.fromkeys(round(float(x), 4) for x in expected_credit_numbers))
            all_credit_vals.extend(
                round(float(x), 4) for x in cited_field_vals.get("credit", [])
            )
            credit_val_set = set(all_credit_vals)

            def _is_credit_sum_or_diff(val: float) -> bool:
                """判断学分值是否为已知合法学分集合中任意两项之和或绝对差。"""
                uniq = sorted(credit_val_set)
                # 候选值过多时裁剪至 ≤200，防止 O(N^2) 校验退化
                if len(uniq) > 80:
                    uniq = [x for x in uniq if x <= 200]
                for i in range(len(uniq)):
                    for j in range(i, len(uniq)):
                        if abs((uniq[i] + uniq[j]) - val) < 0.01:
                            return True
                        if abs(abs(uniq[i] - uniq[j]) - val) < 0.01:
                            return True
                return False

            for a in num_assertions:
                in_credit = a.value is not None and any(
                    abs(a.value - exp) < 0.01 for exp in expected_credit_numbers
                )
                matched_cited_eid: int | None = None
                if a.value is not None:
                    for eid, cand in cited_candidates:
                        cvals = _extract_field_values_from_chunk(cand, a.field)
                        if cand.structured_json:
                            for _v in cand.structured_json.values():
                                cvals.extend(_extract_unit_numbers_from_text(str(_v or ""), a.field))
                        if any(abs(a.value - cv) < 0.01 for cv in cvals):
                            matched_cited_eid = eid
                            break
                in_cited = a.value is not None and any(
                    abs(a.value - cv) < 0.01
                    for cv in cited_field_vals.get(a.field, [])
                )
                in_arith = (
                    a.field == "credit"
                    and a.value is not None
                    and _is_credit_sum_or_diff(a.value)
                )
                if in_credit:
                    a.verdict = "supported"
                    a.evidence_id = matched_cited_eid
                    a.reason = "与系统成绩归集结果一致"
                elif in_cited:
                    a.verdict = "supported"
                    a.evidence_id = matched_cited_eid
                    a.reason = "与培养方案引用原文一致"
                elif in_arith:
                    a.verdict = "supported"
                    a.reason = "与系统学分加减核算一致"
                elif a.field == "credit":
                    # 学分数字与归集/原文/加减核算均不符，直接判为 unsupported 触发拒答
                    a.verdict = "unsupported"
                    a.reason = "credit_number_mismatch"
                else:
                    # 非学分类数字（门数/学时等）未命中仅标为 weak，避免误杀
                    a.verdict = "weak"
                    a.reason = "non_credit_count_unmatched"

            uns_num = sum(
                1 for a in num_assertions if a.field == "credit" and a.verdict == "unsupported"
            )
            weak_cnt = sum(1 for a in num_assertions if a.verdict == "weak")
            weak_ratio = weak_cnt / max(1, len(num_assertions))
            if uns_num > 0:
                return VerifyResult(
                    assertions=num_assertions,
                    unsupported_numeric=uns_num,
                    weak_count=weak_cnt,
                    weak_ratio=weak_ratio,
                    action="refuse",
                    code=R_UNSUPPORTED_NUMBER,
                    banner="转述数字与系统计算结果不一致",
                )
            return VerifyResult(
                assertions=num_assertions,
                weak_count=weak_cnt,
                weak_ratio=weak_ratio,
                action="pass",
            )

        # 常规培养方案问答核验：抽取数值、实体断言，model/hybrid 模式下追加条款断言
        num_asr = self._extract_numeric(answer)
        ent_asr = self._extract_entities(
            db, answer, major=major, grade=grade, normalizer=normalizer
        )
        covered_sents = {a.sentence for a in num_asr + ent_asr if a.sentence}
        clause_asr: list[AssertionItem] = []
        if eff_mode in ("model", "hybrid"):
            clause_asr = await self._extract_clauses(answer, covered_sents)

        # 截断至 max_assertions_check，限制单次核验开销
        all_asr = (num_asr + ent_asr + clause_asr)[: self.settings.max_assertions_check]

        for a in all_asr:
            if a.type == "numeric":
                self._back_check_numeric(a, cited_candidates, ent_asr)
            elif a.type == "entity":
                self._back_check_entity(db, a, cited_candidates, major=major, grade=grade)
            else:
                self._back_check_clause(a, cited_candidates)

        uns_num = sum(1 for a in all_asr if a.type == "numeric" and a.verdict == "unsupported")
        uns_ent = sum(1 for a in all_asr if a.type == "entity" and a.verdict == "unsupported")
        uns_cls = sum(1 for a in all_asr if a.type == "clause" and a.verdict == "unsupported")
        weak = sum(1 for a in all_asr if a.verdict == "weak")
        subtotal_misuse = any(a.reason == "subtotal_misuse" for a in all_asr)
        # 未核实条款与弱依据合并计入 weak_ratio
        weak_ratio = (weak + uns_cls) / max(1, len(all_asr))

        # 非对称裁决：未核实数字零容忍直接拒答；未核实实体或弱依据超阈值降级提示
        if uns_num > 0:
            return VerifyResult(
                assertions=all_asr,
                unsupported_numeric=uns_num,
                unsupported_entity=uns_ent,
                unsupported_clause=uns_cls,
                weak_count=weak,
                weak_ratio=weak_ratio,
                action="refuse",
                code=R_UNSUPPORTED_NUMBER,
                banner="答案包含未在原文中核实的数字",
                subtotal_misuse=subtotal_misuse,
            )

        if uns_ent > 0:
            return VerifyResult(
                assertions=all_asr,
                unsupported_numeric=uns_num,
                unsupported_entity=uns_ent,
                unsupported_clause=uns_cls,
                weak_count=weak,
                weak_ratio=weak_ratio,
                action="degrade",
                code=R_UNSUPPORTED_ENTITY,
                banner="答案包含未在原文中核实的课程实体",
            )

        if weak_ratio > self.settings.weak_ratio_threshold:
            return VerifyResult(
                assertions=all_asr,
                unsupported_numeric=uns_num,
                unsupported_entity=uns_ent,
                unsupported_clause=uns_cls,
                weak_count=weak,
                weak_ratio=weak_ratio,
                action="degrade",
                code=R_WEAK_EVIDENCE,
                banner="以下内容依据不充分，请核对原文引用卡片",
            )

        return VerifyResult(
            assertions=all_asr,
            unsupported_numeric=0,
            unsupported_entity=0,
            unsupported_clause=uns_cls,
            weak_count=weak,
            weak_ratio=weak_ratio,
            action="pass",
        )
