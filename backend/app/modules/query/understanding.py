"""查询理解模块：指代改写、规则优先+LLM 兜底的意图路由、实体归一化与版本覆盖提取（§4.5）。

输入：用户原始问题、多轮历史、专业与年级、可选的归一化器与成绩单存在标记。
输出：`QueryIntent` 结构化对象（改写结果、意图类别、归一化实体、属性、版本覆盖与降级标记）。
上下游：由 `ChatPipeline` 调用；依赖 `CourseNormalizer` 与 `LLMProvider`，输出交由版本解析与双闸门消费。
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any

from sqlalchemy.orm import Session

from app.core.config import Settings, get_settings
from app.core.logging import get_logger
from app.core.prompts import INTENT_CLASSIFY_PROMPT, REWRITE_PROMPT
from app.modules.normalizer.normalizer import CourseNormalizer, EntityMatch
from app.providers.base import ProviderError
from app.providers.llm import LLMProvider

logger = get_logger(__name__)

_COREF_PRONOUNS = (
    "它",
    "他",
    "她",
    "这门",
    "那门",
    "这两门",
    "这几门",
    "这些课",
    "该课",
    "这个",
    "那个",
    "其中",
    "上述",
    "上面",
    "刚才",
    "前者",
    "后者",
)
_COREF_LEAD_RE = re.compile(r"^(?:还有|那么|那|至于|另外|以及|其中|除此以外|除此之外)")
_YEAR_RE = re.compile(r"(20\d{2})\s*[级版年]?")

_CREDIT_RE = re.compile(
    r"(还差|已修|修过|修了|学过|学了|上过|上了|选过|选了|修读过|修完|通过了哪些|够不够|差了|差多少|差几个|几个学分|修满没有|"
    r"还可以修|还能修|还能选|可以修读|可选哪些|还有哪些.{0,10}课|还剩哪些|剩下的.{0,8}课|"
    r"还需要修|还要修|还需修|未修|没修|待修|缺哪些|缺什么|缺口课程|哪些课没修|"
    r"通识.{0,12}(?:类别|模块)|哪个类别|哪几个类别|哪类通识|"
    r"我的学分|我的成绩|我的绩点|我的gpa|平均绩点|平均分|均分|绩点是多少|绩点怎么样|拉低.{0,6}绩点|\bgpa\b|"
    r"成绩单|挂科|挂了|不及格|重修|补考|最高分|最低分|哪门课.*最[高低]|"
    r"我现在的|我的.{0,15}(?:课|选修|必修|通识|模块)|分析一下我的|帮我分析.{0,12}(?:成绩|学分|绩点|课程)|学业情况|学习情况)",
    re.IGNORECASE,
)
_OUT_OF_SCOPE_RE = re.compile(
    r"(选课规划|该选什么|推荐课程|推荐选|排课表|排一下.*课表|保研|绩点排名|"
    r"能不能毕业|能毕业吗|能否毕业|学位授予|授予学位|拿到学位|达标了吗|判定.*达标|"
    r"替代课|免修审批|哪位老师|哪个老师|给分高|工资最高|哪家公司)"
)
_CONDITION_RE = re.compile(
    r"(?:条件|资格|要求|能不能|可以吗|需要什么|前提).*(?:转专业|辅修|重修|免修|降级|实验班|卓越计划)|"
    r"(?:转专业|辅修|重修|免修|降级|实验班|卓越计划).*(?:条件|资格|要求|怎么|如何)"
)
_FACTUAL_RE = re.compile(
    r"(多少学分|几学分|学分|学时|第几学期|什么时候开|开课学期|先修|什么性质|属于哪个模块|课程编码|培养目标)"
)

_ATTR_MAP = {
    "学分": ["学分"],
    "学时": ["学时", "总学时", "理论学时", "实验学时"],
    "学期": ["学期", "开课学期", "什么时候开"],
    "先修": ["先修"],
    "课程性质": ["课程性质", "必修", "选修", "核心", "平台"],
    "条件": ["条件", "资格", "要求", "前提"],
}


@dataclass
class QueryIntent:
    """查询理解输出的结构化意图对象，贯穿检索、过滤、闸门与生成全链路。"""

    original: str
    rewritten: str
    rewrite_applied: bool
    intent: str  # factual | condition | credit | out_of_scope
    entities: list[EntityMatch] = field(default_factory=list)
    attributes: list[str] = field(default_factory=list)
    major: str = "软件工程"
    grade: int | None = None
    version_override: int | None = None
    unknown_entity: bool = False
    exclude_reason: str | None = None
    degraded: list[str] = field(default_factory=list)


def _needs_rewrite(question: str, has_entity: bool) -> bool:
    """判断是否需要结合多轮历史做指代消解或省略补全。"""
    q = question.strip()
    if any(p in q for p in _COREF_PRONOUNS):
        return True
    if _COREF_LEAD_RE.match(q):
        return True
    # 短句且不含已知课程实体时，通常是承接上文的追问（如“先修课呢？”）
    if len(q) < 8 and not has_entity:
        return True
    return False


def _still_has_coref(text: str) -> bool:
    """检测改写结果是否仍残留未消解的核心指代词。"""
    return any(p in text for p in ("它", "这门", "那门", "该课", "那个", "前者", "后者"))


def _classify_intent_rule(question: str) -> str | None:
    """规则优先意图路由：范围外 → 学分/成绩 → 条件/政策 → 事实查询。"""
    if _OUT_OF_SCOPE_RE.search(question):
        return "out_of_scope"
    if _CREDIT_RE.search(question):
        return "credit"
    if _CONDITION_RE.search(question):
        return "condition"
    if _FACTUAL_RE.search(question):
        return "factual"
    return None


def _extract_attributes(question: str) -> list[str]:
    """抽取问题关注的课程/条款属性标签，用于后续字段级检索与提示辅助。"""
    attrs: list[str] = []
    for attr, kws in _ATTR_MAP.items():
        if any(kw in question for kw in kws):
            attrs.append(attr)
    return attrs


class QueryUnderstanding:
    """将对话式用户问题转换为结构化 `QueryIntent`。"""

    def __init__(
        self,
        llm_provider: LLMProvider | None = None,
        settings: Settings | None = None,
    ) -> None:
        self.settings = settings or get_settings()
        self.llm = llm_provider or LLMProvider(self.settings)

    async def understand(
        self,
        db: Session,
        question: str,
        *,
        history: list[dict[str, str]] | None = None,
        major: str,
        grade: int | None,
        normalizer: CourseNormalizer | None = None,
        rewrite_enabled: bool = True,
        has_transcript: bool = False,
    ) -> QueryIntent:
        """执行指代改写、意图路由、实体归一化与培养方案年份覆盖提取。"""
        q_clean = question.strip()
        hist = history or []
        norm = normalizer or CourseNormalizer(db=db, settings=self.settings)
        degraded: list[str] = []

        # 预检实体：避免对短但已自包含课程名的提问（如“高数学分”）做多余改写
        pre_entities: list[EntityMatch] = []
        if grade is not None:
            pre_entities = norm.normalize(q_clean, grade, major=major, mode="qa")
        has_known_pre = any(e.course_code is not None for e in pre_entities)

        # 1. 指代改写（仅在开启改写、存在历史且触发改写条件时调用 LLM，最多重试 2 次）
        rewritten = q_clean
        rewrite_applied = False
        if rewrite_enabled and hist and _needs_rewrite(q_clean, has_known_pre):
            if self.llm.available:
                # 仅截取最近 5 条消息且每条限制 200 字，控制改写时延与干扰噪声
                hist_text = "\n".join(
                    f"{'用户' if m['role'] == 'user' else '助手'}：{m['content'][:200]}"
                    for m in hist[-5:]
                )
                prompt = REWRITE_PROMPT.format(history=hist_text, question=q_clean)
                for _attempt in range(2):
                    try:
                        resp = await self.llm.chat(
                            [{"role": "user", "content": prompt}],
                            temperature=0.0,
                            max_tokens=1024,
                            timeout_read=self.settings.rewrite_timeout,
                        )
                        lines = [ln.strip() for ln in (resp.content or "").splitlines() if ln.strip()]
                        cand = lines[0] if lines else ""
                        # 首行有效且不再残留指代词时采纳并提前结束重试
                        if cand and not _still_has_coref(cand):
                            rewritten = cand
                            rewrite_applied = cand != q_clean
                            break
                        if cand:
                            rewritten = cand
                    except ProviderError as exc:
                        logger.warning("Query rewrite failed: %s", exc.message)
                        degraded.append("no_rewrite")
                        rewritten = q_clean
                        rewrite_applied = False
                        break
                # 两次改写后仍未消解指代时回退原句，避免引入错误改写
                if _still_has_coref(rewritten) and not rewrite_applied:
                    rewritten = q_clean
            else:
                degraded.append("no_rewrite")

        # 2. 意图分类：正则规则优先，未命中时交由 LLM 兜底分类
        intent = _classify_intent_rule(rewritten)
        exclude_reason: str | None = None
        has_self_ref = bool(re.search(r"(?:我|我的|本人|自己)", rewritten))
        if intent is None:
            if self.llm.available:
                try:
                    resp = await self.llm.chat(
                        [
                            {
                                "role": "user",
                                "content": INTENT_CLASSIFY_PROMPT.format(question=rewritten),
                            }
                        ],
                        temperature=0.0,
                        max_tokens=512,
                        timeout_read=self.settings.rewrite_timeout,
                    )
                    lbl = resp.content.strip().lower()
                    for valid in ("factual", "condition", "credit", "out_of_scope"):
                        if valid in lbl:
                            intent = valid
                            break
                except ProviderError:
                    pass
            # LLM 不可用或解析失败时：若已导入成绩单且含第一人称，偏向学分/成绩意图
            if intent is None:
                intent = "credit" if (has_transcript and has_self_ref) else "factual"

        # 保护个人成绩单提问：避免 LLM 兜底将未命中明确禁区的个人查询误判为 out_of_scope
        if (
            intent == "out_of_scope"
            and has_transcript
            and has_self_ref
            and not _OUT_OF_SCOPE_RE.search(rewritten)
        ):
            intent = "credit"

        if intent == "out_of_scope":
            exclude_reason = "超出培养方案事实性问答能力范围"

        # 3. 基于最终改写句执行实体归一化；学分/范围外意图不因未登录实体触发拒答
        entities: list[EntityMatch] = []
        unknown_entity = False
        if grade is not None:
            entities = norm.normalize(rewritten, grade, major=major, mode="qa")
            unknown_entity = (
                any(e.method == "none" for e in entities)
                if intent not in ("credit", "out_of_scope")
                else False
            )

        # 提取用户显式提到的年份（如“2020版”），供 VersionResolver 覆盖会话默认年级
        m_yr = _YEAR_RE.search(rewritten)
        version_override = int(m_yr.group(1)) if m_yr else None

        return QueryIntent(
            original=q_clean,
            rewritten=rewritten,
            rewrite_applied=rewrite_applied,
            intent=intent,
            entities=entities,
            attributes=_extract_attributes(rewritten),
            major=major,
            grade=grade,
            version_override=version_override,
            unknown_entity=unknown_entity,
            exclude_reason=exclude_reason,
            degraded=degraded,
        )
