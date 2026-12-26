"""重排模块（含 `[0, 1]` 分数自适应归一化、异常回退与关键证据保底，§4.7）。

职责：
    调用 `RerankProvider` 对 RRF 候选池重新打分截断至 `top_n`；
    对模型原始分数执行自适应归一化避免误拉高 `0.0` 分数，并在截断前执行关键课程行/学分汇总行保底，
    当重排服务不可用或报错时自动平滑回退到 RRF 顺序。

输入 / 输出：
    - 输入：查询文本、RRF 候选列表、`top_n`、`enabled` 及可选 `required_course_codes`。
    - 输出：`RerankResult`（含最终候选列表、`used_rerank` 标志及降级标记 `degraded`）。

上下游调用关系：
    - 上游依赖：`app.modules.retriever.retriever.Candidate`、`app.providers.rerank.RerankProvider`。
    - 下游调用方：`app.core.pipeline`。
"""
from __future__ import annotations

import math
import re
from dataclasses import dataclass, field

from app.core.config import Settings, get_settings
from app.core.logging import get_logger
from app.modules.retriever.retriever import Candidate
from app.providers.base import ProviderError
from app.providers.rerank import RerankProvider

logger = get_logger(__name__)

_CREDIT_SUMMARY_QUERY_RE = re.compile(
    r"(要求多少学分|分别要求|学分要求|总学分|学分比例)"
)


def _is_summary_candidate(c: Candidate) -> bool:
    """判断候选是否为不含课程编码的“学分比例 / 基本信息及学分要求”汇总表行。"""
    return c.course_code is None and (
        "学分比例" in (c.path or "") or "基本信息及学分要求" in (c.path or "")
    )


def _retain_essential_candidates(
    top: list[Candidate],
    all_candidates: list[Candidate],
    query: str,
    required_course_codes: list[str] | None,
) -> list[Candidate]:
    """关键证据保底：防止 `top_n` 截断将必选课程行或学分汇总行挤出最终上下文。

    两类保底策略（互斥执行）：
    1. 问句存在已归一化的 `required_course_codes`：先保护已在 `top` 中出现的每个课程码首条记录，
       再用全量候选中得分最高的缺失课程替换末尾未受保护的槽位。
    2. 否则若问句属于学分要求/比例汇总类查询：按模块关键词（含「...」引号内模块名）命中数
       排序汇总池，将最相关的最多 3 条置顶并截断保持总长度不变。
    """
    if not top:
        return top
    out = list(top)
    protected_indices: set[int] = set()

    req_codes = [c for c in (required_course_codes or []) if c]
    if req_codes:
        req_set = set(req_codes)
        # 先锁定已在 top 中的每个必选课程首条命中，防止后续替换误删已保底课程
        seen_codes: set[str] = set()
        for idx, cand in enumerate(out):
            if cand.course_code in req_set and cand.course_code not in seen_codes:
                protected_indices.add(idx)
                seen_codes.add(cand.course_code)

        for code in req_codes:
            if code in seen_codes:
                continue
            matches = [c for c in all_candidates if c.course_code == code]
            if not matches:
                continue
            matches.sort(
                key=lambda x: (
                    x.rerank_score if x.rerank_score is not None else -1.0,
                    x.rrf_score,
                ),
                reverse=True,
            )
            best = matches[0]
            # 从尾部向前寻找最后一个未受保护的槽位进行替换
            replace_idx = next(
                (i for i in range(len(out) - 1, -1, -1) if i not in protected_indices),
                None,
            )
            if replace_idx is not None:
                out[replace_idx] = best
                protected_indices.add(replace_idx)
                seen_codes.add(code)
    elif _CREDIT_SUMMARY_QUERY_RE.search(query or ""):
        module_kws = [
            kw
            for kw in (
                "专业核心",
                "专业基础",
                "专业选修",
                "专业平台",
                "个性选修",
                "通识教育",
                "通识",
                "公共基础",
                "创新创业",
                "实践",
                "学位学分",
                "总学分",
            )
            if kw in (query or "")
        ]
        for bracket_txt in re.findall(r"「([^」]{2,20})」", query or ""):
            stem = re.sub(r"[（(][^）)]*[）)]", "", bracket_txt).strip()
            stem = re.sub(r"课程$", "课", stem)
            if len(stem) >= 2 and stem not in module_kws:
                module_kws.append(stem)

        def _kw_hits(cand: Candidate) -> int:
            if not module_kws:
                return 0
            txt = cand.text or ""
            return sum(1 for kw in module_kws if kw in txt)

        summary_pool = [c for c in all_candidates if _is_summary_candidate(c)]
        summary_pool.sort(
            key=lambda x: (
                _kw_hits(x),
                x.rerank_score if x.rerank_score is not None else -1.0,
                x.rrf_score,
            ),
            reverse=True,
        )
        if summary_pool:
            priority = summary_pool[:3]
            priority_ids = {c.chunk_id for c in priority}
            rest = [c for c in out if c.chunk_id not in priority_ids]
            out = (priority + rest)[: len(out)]

    return out


def _sigmoid(x: float) -> float:
    """数值稳定版 Sigmoid（分正负分支防止指数溢出）。"""
    if x >= 0:
        return 1.0 / (1.0 + math.exp(-x))
    z = math.exp(x)
    return z / (1.0 + z)


def normalize_rerank_scores(scores: list[float], mode: str = "auto") -> list[float]:
    """归一化重排分数至可比较区间。

    在 `auto` 模式下，若全部分数已落在 `[0, 1]`（例如 DashScope `gte-rerank-v2` 输出），
    则原样保留，避免误套 sigmoid 把 `0.0` 拉高成 `0.5` 而破坏低分拒答门控。
    """
    if not scores:
        return []
    if mode == "none":
        return list(scores)
    if mode == "auto" and all(0.0 <= s <= 1.0 for s in scores):
        return list(scores)
    return [_sigmoid(s) for s in scores]


@dataclass
class RerankResult:
    """重排阶段输出容器，标记是否真正使用了重排模型及降级标签。"""

    candidates: list[Candidate] = field(default_factory=list)
    used_rerank: bool = True
    degraded: list[str] = field(default_factory=list)


class Reranker:
    """调用 `RerankProvider` 重排 RRF 候选池，异常/未配置时回退至 RRF 原始顺序并执行关键证据保底。"""

    def __init__(
        self,
        provider: RerankProvider | None = None,
        settings: Settings | None = None,
    ) -> None:
        self.settings = settings or get_settings()
        self.provider = provider or RerankProvider(self.settings)

    async def rerank(
        self,
        query: str,
        candidates: list[Candidate],
        *,
        top_n: int | None = None,
        enabled: bool = True,
        required_course_codes: list[str] | None = None,
    ) -> RerankResult:
        n = top_n or self.settings.rerank_top_n
        if not candidates:
            return RerankResult(candidates=[], used_rerank=False)

        pool = candidates[: self.settings.fused_top_k]
        # 主动关闭重排时不计入 degraded；仅在启用但模型不可用/返回空/异常时记录 no_rerank
        if not enabled or not self.provider.available:
            retained = _retain_essential_candidates(
                pool[:n], candidates, query, required_course_codes
            )
            return RerankResult(
                candidates=retained,
                used_rerank=False,
                degraded=["no_rerank"] if enabled else [],
            )

        docs = [c.text for c in pool]
        try:
            ranked_pairs = await self.provider.rerank(query, docs, top_n=n)
            if not ranked_pairs:
                retained = _retain_essential_candidates(
                    pool[:n], candidates, query, required_course_codes
                )
                return RerankResult(
                    candidates=retained,
                    used_rerank=False,
                    degraded=["no_rerank"],
                )
            raw_scores = [sc for _, sc in ranked_pairs]
            norm_scores = normalize_rerank_scores(raw_scores, mode="auto")
            out: list[Candidate] = []
            for (idx, _raw), nsc in zip(ranked_pairs, norm_scores):
                if 0 <= idx < len(pool):
                    cand = pool[idx]
                    cand.rerank_score = round(float(nsc), 6)
                    out.append(cand)
            retained = _retain_essential_candidates(
                out[:n], candidates, query, required_course_codes
            )
            return RerankResult(candidates=retained, used_rerank=True, degraded=[])
        except ProviderError as exc:
            logger.warning("Rerank failed, falling back to RRF order: %s", exc.message)
            retained = _retain_essential_candidates(
                pool[:n], candidates, query, required_course_codes
            )
            return RerankResult(
                candidates=retained,
                used_rerank=False,
                degraded=["no_rerank"],
            )
