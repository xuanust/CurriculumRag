"""Answer generator using Appendix B-2 / B-4 prompts and LLMProvider."""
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
    """Generates cited answers strictly grounded in retrieved context."""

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
        prompt = GENERATE_MAIN_PROMPT.format(
            major=major,
            version_label=f"{grade}版培养方案",
            context=context.prompt_text or "（无可用证据片段）",
            credit_result=credit_result_text or "（无）",
            question=question,
        )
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
        msgs = self.build_messages(
            question=question,
            context=context,
            major=major,
            grade=grade,
            credit_result_text=credit_result_text,
        )
        return await self.llm.chat(msgs)

    async def narrate_credit(self, credit_result_json: str) -> LLMResponse:
        prompt = CREDIT_NARRATE_PROMPT.format(credit_result=credit_result_json)
        return await self.llm.chat([{"role": "user", "content": prompt}])
