"""断言校验：核对答案中的数字是否能在证据中回溯（MVP 规则版）。

方案 §6.4.3 / 附录 B-6：
- 答案数字必须在证据数字中（4 与 4.0 视为相等）；
- 数字来自"小计"行而断言用作要求学分 → subtotal_misuse（unsupported）。
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field

# 「要求/多少学分」类语义关键词，用于判定小计误用
_CREDIT_DEMAND_HINTS = ["要求", "需要", "应修", "毕业", "多少学分", "学分要求", "要求学分"]

_CITE_RE = re.compile(r"\[\d+\]")


@dataclass
class Verdict:
    passed: bool
    unsupported_numbers: list[str] = field(default_factory=list)
    subtotal_misuse: bool = False
    reason: str = ""


def _numbers(text: str) -> list[tuple[str, float]]:
    """返回 [(原始串, 浮点值)]，用于比较与回显。跳过年份（19xx/20xx）。"""
    out: list[tuple[str, float]] = []
    for m in re.finditer(r"\d+(?:\.\d+)?", text or ""):
        raw = m.group()
        if re.fullmatch(r"(?:19|20)\d{2}", raw):
            continue  # 年份/年级不作为需核对的事实数字
        try:
            out.append((raw, float(raw)))
        except ValueError:
            pass
    return out


class AssertionVerifier:
    def __init__(self, require_credit_agree: bool = True) -> None:
        self.require_credit_agree = require_credit_agree

    def back_check(self, answer: str, evidence_hits: list) -> Verdict:
        """回查：答案数字 ⊆ 证据数字；小计数字作要求学分 → subtotal_misuse。"""
        # 移除引用标记，避免 [1] 被当成数字
        clean_answer = _CITE_RE.sub("", answer or "")

        ev_all: set[float] = set()
        ev_non_subtotal: set[float] = set()
        subtotal_nums: set[float] = set()
        for h in evidence_hits:
            nums = {v for _, v in _numbers(h.text)}
            ev_all |= nums
            if getattr(h, "is_subtotal", False):
                subtotal_nums |= nums
            else:
                ev_non_subtotal |= nums

        ans_nums = _numbers(clean_answer)
        if not ans_nums:
            return Verdict(True)

        raw_by_val: dict[float, str] = {v: r for r, v in ans_nums}
        unsupported: list[tuple[str, float]] = [(r, v) for r, v in ans_nums if v not in ev_all]
        # 小计误用：数字仅出现在小计行（不在任何非小计证据），且问题为「要求学分」语义
        subtotal_used = [v for _, v in ans_nums if v in subtotal_nums and v not in ev_non_subtotal]

        is_credit_demand = any(k in (answer or "") for k in _CREDIT_DEMAND_HINTS)
        if subtotal_used and is_credit_demand:
            return Verdict(
                False,
                unsupported_numbers=[raw_by_val.get(v, str(v)) for v in subtotal_used],
                subtotal_misuse=True,
                reason="答案将小计行数字作为要求学分依据",
            )

        if unsupported:
            return Verdict(
                False,
                unsupported_numbers=[r for r, _ in unsupported],
                reason="答案含无法在证据中核对的数字",
            )
        return Verdict(True)
