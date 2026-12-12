"""生成器：组装证据上下文 + 调用 LLM + 输出引用卡片。"""
from __future__ import annotations

from dataclasses import dataclass, field

from app.core.prompts import GENERATE_PROMPT
from app.modules.retriever import Hit
from app.providers.llm import LLMProvider


@dataclass
class Citation:
    index: int
    doc_code: str
    grade: int
    chunk_type: str
    page_no: int
    table_no: str | None
    row_no: int | None
    snippet: str
    is_subtotal: bool
    path: str = ""


@dataclass
class GeneratedAnswer:
    text: str
    citations: list[Citation]
    citations_used: list[int]


class Generator:
    def __init__(self) -> None:
        self.llm = LLMProvider()

    def generate(self, question: str, hits: list[Hit], credit_result: str = "") -> GeneratedAnswer:
        citations = _build_citations(hits[:6])
        context = "\n\n".join(
            f"[{i + 1}]（{c.doc_code} {c.grade}级 第{c.page_no}页"
            f"{f' 表{c.table_no} 行{c.row_no}' if c.table_no else ''}"
            f"{'【小计】' if c.is_subtotal else ''}）{c.snippet}"
            for i, c in enumerate(citations)
        )
        prompt = GENERATE_PROMPT.format(context=context, question=question)
        if credit_result:
            prompt += f"\n\n【系统计算结果】\n{credit_result}"
        text = self.llm.generate(prompt)
        used = _extract_used_indices(text, len(citations))
        return GeneratedAnswer(text=text, citations=citations, citations_used=used or [1])


def _build_citations(hits: list[Hit]) -> list[Citation]:
    out = []
    for i, h in enumerate(hits, start=1):
        out.append(Citation(
            index=i, doc_code=h.doc_code, grade=h.grade, chunk_type=h.chunk_type,
            page_no=h.page_no, table_no=h.table_no, row_no=h.row_no,
            snippet=h.text[:200], is_subtotal=h.is_subtotal,
        ))
    return out


def _extract_used_indices(text: str, n: int) -> list[int]:
    import re

    idx = set()
    for m in re.finditer(r"\[(\d+)\]", text):
        v = int(m.group(1))
        if 1 <= v <= n:
            idx.add(v)
    return sorted(idx)
