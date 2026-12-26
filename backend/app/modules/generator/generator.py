"""答案生成器：基于附录 B-2 / B-4 提示词与 LLMProvider 生成带引用的受约束回答。

输入：用户问题、`BuiltContext` 证据上下文、专业/年级与可选的确定性学分归集结果文本。
输出：流式文本分片迭代器或完整 `LLMResponse`。
上下游：由 `ChatPipeline` 调用，依赖 `LLMProvider` 与提示词模板；输出交由 `AssertionVerifier` 回查与 `CitationBuilder` 重排。
"""
from __future__ import annotations

from collections.abc import AsyncIterator

from app.core.config import Settings, get_settings
from app.core.prompts import (
    CREDIT_NARRATE_PROMPT,
    CREDIT_NARRATE_RULES_ADDON,
    GENERATE_MAIN_PROMPT,
)
from app.modules.generator.context_builder import BuiltContext
from app.providers.llm import LLMProvider, LLMResponse


class Generator:
    """严格依据检索上下文生成带引用角标 `[n]` 答案的生成器。"""

    def __init__(
        self,
        llm_provider: LLMProvider | None = None,
        settings: Settings | None = None,
    ) -> None:
        self.settings = settings or get_settings()
        self.llm = llm_provider or LLMProvider(self.settings)

    def build_messages(
        self,
        *,
        question: str,
        context: BuiltContext,
        major: str,
        grade: int,
        credit_result_text: str = "",
    ) -> list[dict[str, str]]:
        """填充主生成提示词；若携带确定性学分结果，则追加数值转述约束条款。"""
        prompt = GENERATE_MAIN_PROMPT.format(
            major=major,
            version_label=f"{grade}版培养方案",
            context=context.prompt_text or "（无可用证据片段）",
            credit_result=credit_result_text or "（无）",
            question=question,
        )
        # 仅在个人学分/成绩问答场景附加转述防篡改规则，避免污染普通方案问答提示词
        if credit_result_text:
            prompt = prompt + CREDIT_NARRATE_RULES_ADDON
        return [{"role": "user", "content": prompt}]

    async def stream_answer(
        self,
        *,
        question: str,
        context: BuiltContext,
        major: str,
        grade: int,
        credit_result_text: str = "",
        usage_out: dict[str, int] | None = None,
    ) -> AsyncIterator[str]:
        """以流式方式调用 LLM 输出回答片段，并可选通过 `usage_out` 回填 token 用量。"""
        msgs = self.build_messages(
            question=question,
            context=context,
            major=major,
            grade=grade,
            credit_result_text=credit_result_text,
        )
        async for chunk in self.llm.stream_chat(msgs, usage_out=usage_out):
            yield chunk

    async def generate_answer(
        self,
        *,
        question: str,
        context: BuiltContext,
        major: str,
        grade: int,
        credit_result_text: str = "",
    ) -> LLMResponse:
        """非流式生成完整回答，适用于批处理或离线评测场景。"""
        msgs = self.build_messages(
            question=question,
            context=context,
            major=major,
            grade=grade,
            credit_result_text=credit_result_text,
        )
        return await self.llm.chat(msgs)

    async def narrate_credit(self, credit_result_json: str) -> LLMResponse:
        """将结构化学分归集 JSON 转述为自然语言说明（附录 B-4 提示词）。"""
        prompt = CREDIT_NARRATE_PROMPT.format(credit_result=credit_result_json)
        return await self.llm.chat([{"role": "user", "content": prompt}])
