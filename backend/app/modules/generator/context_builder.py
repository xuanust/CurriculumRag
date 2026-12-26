"""上下文构建器：按 [1]..[n] 组装证据片段，支持受控父窗口展开与小计行误引警示（§4.8）。

输入：重排后的 `Candidate` 列表与数据库会话（用于回查父级 `Block`）。
输出：`BuiltContext`（渲染后的 Prompt 证据文本、条目列表与估算 token 数）。
上下游：由 `ChatPipeline` 调用，读取 `Block` 表并调用 `estimate_tokens`，输出交由 `Generator` 使用。
"""
from __future__ import annotations

import json
from dataclasses import dataclass, field

from sqlalchemy.orm import Session

from app.core.config import Settings, get_settings
from app.db.models import Block, Chunk
from app.modules.chunker.chunker import estimate_tokens
from app.modules.retriever.retriever import Candidate


@dataclass
class ContextItem:
    """单条编号证据项，保留候选切片信息及展开的父窗口文本。"""

    index: int
    candidate: Candidate
    parent_window: str = ""
    rendered_text: str = ""


@dataclass
class BuiltContext:
    """构建完成的上下文集合及总 token 估算值。"""

    items: list[ContextItem] = field(default_factory=list)
    prompt_text: str = ""
    total_tokens: int = 0


class ContextBuilder:
    """按 [1]..[n] 编号组装生成证据，并将父窗口展开控制在总预算 40% 以内。"""

    def __init__(self, settings: Settings | None = None) -> None:
        self.settings = settings or get_settings()

    def _build_table_window(self, db: Session, cand: Candidate) -> str:
        """构建表格父窗口：表头路径 + 所属模块 + 目标行前后 ±2 行 + 表注。"""
        block = db.query(Block).filter(Block.id == cand.block_id).first()
        if not block or not block.structured_json:
            return ""
        try:
            sjson = json.loads(block.structured_json)
        except json.JSONDecodeError:
            return ""
        tbl = sjson.get("table") or {}
        rows = tbl.get("rows") or []
        footnotes = tbl.get("footnotes") or []

        lines: list[str] = [f"所属表格：{block.heading}（{block.path}）"]
        if cand.module_code:
            lines.append(f"所属模块：{cand.module_code}")

        if cand.row_no is not None and rows:
            idx = next(
                (i for i, r in enumerate(rows) if r.get("row_no") == cand.row_no),
                None,
            )
            if idx is not None:
                # 仅展开目标行前后各 2 行，兼顾上下文语义与 token 预算
                lo = max(0, idx - 2)
                hi = min(len(rows), idx + 3)
                lines.append("邻近表格行：")
                for r in rows[lo:hi]:
                    cells = r.get("cells") or {}
                    # 超过 14 列的宽表过滤占位列名（如“列”“列_1”），降低噪声
                    is_wide = len(cells) > 14
                    summary_parts: list[str] = []
                    for k, v in cells.items():
                        if not v:
                            continue
                        if is_wide and k.startswith("列") and (k == "列" or k[1:].lstrip("_").isdigit()):
                            continue
                        label = "课程类别" if (k == "列" and not is_wide) else k
                        summary_parts.append(f"{label}:{v}")
                    summary = "；".join(summary_parts)
                    # 对小计行显式打标，提示模型区分“课程之和”与“要求学分”
                    tag = " [小计]" if r.get("is_subtotal") else ""
                    lines.append(f"- 第{r.get('row_no')}行{tag}：{summary}")
        for fn in footnotes:
            lines.append(f"表注：{fn}")
        return "\n".join(lines)

    def _build_prose_window(self, db: Session, cand: Candidate) -> str:
        """构建条款/正文父窗口，返回所属块完整纯文本。"""
        block = db.query(Block).filter(Block.id == cand.block_id).first()
        if not block:
            return ""
        return f"所属条款全文（{block.path}）：\n{block.text_plain}"

    def build(
        self,
        db: Session,
        candidates: list[Candidate],
        *,
        budget_tokens: int | None = None,
        expand_parent: bool = True,
    ) -> BuiltContext:
        """组装带出处元数据、小计警示与受控父窗口的证据上下文。"""
        total_budget = budget_tokens or self.settings.max_context_tokens
        # 父窗口最多占总上下文预算的 40%，防止单块全文挤占核心命中片段
        parent_budget = int(total_budget * 0.40)
        used_parent_tokens = 0
        # 同一 block_id 仅展开一次，避免多个邻近切片重复拼接父窗口
        expanded_parents: set[int] = set()
        expand_count = 0

        items: list[ContextItem] = []
        sections: list[str] = []

        for idx, cand in enumerate(candidates, start=1):
            hdr = (
                f"[{idx}] 文档：{cand.doc_code}｜{cand.grade}级｜第{cand.page_no}页｜"
                f"路径：{cand.path}"
                + (f"｜第{cand.row_no}行" if cand.row_no is not None else "")
            )
            parts = [hdr, cand.text]
            # 小计警示：明确阻断模型将表内小计值误述为毕业要求学分
            if cand.is_subtotal:
                parts.append(
                    "（此行“小计”为本表列出课程学分之和，不是要求学分，不得作为毕业要求引用。）"
                )

            parent_txt = ""
            # 同时受展开开关、块去重、最大展开块数及剩余父窗口配额四重约束
            if (
                expand_parent
                and cand.block_id not in expanded_parents
                and expand_count < self.settings.parent_expand_max
                and used_parent_tokens < parent_budget
            ):
                if cand.chunk_type in ("table_row", "table_note", "table_header"):
                    candidate_parent = self._build_table_window(db, cand)
                else:
                    candidate_parent = self._build_prose_window(db, cand)

                ptok = estimate_tokens(candidate_parent)
                if candidate_parent and (used_parent_tokens + ptok <= parent_budget):
                    parent_txt = candidate_parent
                    used_parent_tokens += ptok
                    expanded_parents.add(cand.block_id)
                    expand_count += 1
                    parts.append(parent_txt)

            rendered = "\n".join(parts)
            items.append(
                ContextItem(
                    index=idx,
                    candidate=cand,
                    parent_window=parent_txt,
                    rendered_text=rendered,
                )
            )
            sections.append(rendered)

        prompt_text = "\n\n".join(sections)
        return BuiltContext(
            items=items,
            prompt_text=prompt_text,
            total_tokens=estimate_tokens(prompt_text),
        )
