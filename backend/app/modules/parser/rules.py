"""Parser rule-library loader (base.yaml -> {doc_code}.yaml)."""
from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml

from app.core.config import get_settings


@dataclass
class ParserProfile:
    """Merged parsing rules for a document."""

    doc_code: str = "base"
    page_range: list[int] | None = None
    cmap_repair: bool = False
    table_detect_strategy: str = "lines"
    min_table_rows: int = 2
    min_table_cols: int = 3
    header_max_rows: int = 2
    continuation_bottom_ratio: float = 0.92
    footnote_font_delta: float = 1.5
    subtotal_keywords: list[str] = field(
        default_factory=lambda: ["小计", "合计", "总计", "合 计"]
    )
    continuation_keywords: list[str] = field(
        default_factory=lambda: ["续表", "接上页"]
    )
    footnote_prefixes: list[str] = field(
        default_factory=lambda: ["注：", "注:", "说明：", "说明:", "备注：", "备注:"]
    )
    field_alias: dict[str, str] = field(default_factory=dict)
    ignore_line_patterns: list[str] = field(default_factory=list)
    exclude_sections: list[str] = field(default_factory=list)
    exclude_row_markers: list[str] = field(default_factory=list)
    module_heading_map: dict[str, str] = field(default_factory=dict)


def _deep_merge(base: dict[str, Any], override: dict[str, Any]) -> dict[str, Any]:
    merged = dict(base)
    for k, v in override.items():
        if isinstance(v, dict) and isinstance(merged.get(k), dict):
            merged[k] = _deep_merge(merged[k], v)
        else:
            merged[k] = v
    return merged


def load_parser_profile(
    doc_code: str, rules_dir: Path | None = None
) -> ParserProfile:
    """Load base.yaml merged with optional {doc_code}.yaml."""
    rdir = rules_dir or get_settings().parse_rules_path
    data: dict[str, Any] = {}
    base_file = rdir / "base.yaml"
    if base_file.exists():
        data = yaml.safe_load(base_file.read_text(encoding="utf-8")) or {}

    override_file = rdir / f"{doc_code}.yaml"
    if override_file.exists():
        ov = yaml.safe_load(override_file.read_text(encoding="utf-8")) or {}
        data = _deep_merge(data, ov)

    return ParserProfile(
        doc_code=doc_code,
        page_range=data.get("page_range"),
        cmap_repair=bool(data.get("cmap_repair", False)),
        table_detect_strategy=str(data.get("table_detect_strategy", "lines")),
        min_table_rows=int(data.get("min_table_rows", 2)),
        min_table_cols=int(data.get("min_table_cols", 3)),
        header_max_rows=int(data.get("header_max_rows", 2)),
        continuation_bottom_ratio=float(data.get("continuation_bottom_ratio", 0.92)),
        footnote_font_delta=float(data.get("footnote_font_delta", 1.5)),
        subtotal_keywords=list(data.get("subtotal_keywords") or ["小计", "合计", "总计", "合 计"]),
        continuation_keywords=list(data.get("continuation_keywords") or ["续表", "接上页"]),
        footnote_prefixes=list(
            data.get("footnote_prefixes") or ["注：", "注:", "说明：", "说明:", "备注：", "备注:"]
        ),
        field_alias=dict(data.get("field_alias") or {}),
        ignore_line_patterns=list(data.get("ignore_line_patterns") or []),
        exclude_sections=list(data.get("exclude_sections") or []),
        exclude_row_markers=list(data.get("exclude_row_markers") or []),
        module_heading_map=dict(data.get("module_heading_map") or {}),
    )
