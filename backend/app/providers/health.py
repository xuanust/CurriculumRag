"""外部模型依赖健康探测缓存（默认 60 秒 TTL），供 `/api/health/deps` 复用。

职责：
- 使用双重检查锁（`asyncio.Lock`）防止并发请求同时击穿外部探针；
- 并行探测 DeepSeek LLM、Embedding 与 Rerank 三项云端服务并聚合总状态。

输入/输出：
- 输入：LLM/Embed/Rerank Provider 实例及可选 `force` 强制刷新标记；
- 输出：包含总状态（`ok`/`degraded`）及各服务延迟/可达性详情的字典。

上下游调用关系：
- 上游：`app.api.routes_health.health_deps`；
- 下游：调用 `LLMProvider.probe`、`EmbedProvider.probe`、`RerankProvider.probe`。
"""
from __future__ import annotations

import asyncio
import time
from typing import Any

from app.providers.embed import EmbedProvider
from app.providers.llm import LLMProvider
from app.providers.rerank import RerankProvider


class DepsHealthCache:
    """缓存外部 Provider 连通性探测结果（默认 60 秒过期，避免高频外网调用）。"""

    def __init__(self, ttl_seconds: float = 60.0) -> None:
        self.ttl_seconds = ttl_seconds
        self._cached_at: float = 0.0
        self._cached_payload: dict[str, Any] | None = None
        self._lock = asyncio.Lock()

    async def check(
        self,
        llm: LLMProvider,
        embed: EmbedProvider,
        rerank: RerankProvider,
        *,
        force: bool = False,
    ) -> dict[str, Any]:
        """返回缓存或实时并发探测的三方模型服务健康状态（加锁防惊群）。"""
        now = time.monotonic()
        if (
            not force
            and self._cached_payload is not None
            and (now - self._cached_at) < self.ttl_seconds
        ):
            return self._cached_payload

        async with self._lock:
            now = time.monotonic()
            if (
                not force
                and self._cached_payload is not None
                and (now - self._cached_at) < self.ttl_seconds
            ):
                return self._cached_payload

            ds_res, em_res, rr_res = await asyncio.gather(
                llm.probe(), embed.probe(), rerank.probe()
            )
            all_ok = bool(
                ds_res.get("reachable")
                and em_res.get("reachable")
                and rr_res.get("reachable")
            )
            payload = {
                "status": "ok" if all_ok else "degraded",
                "deepseek": ds_res,
                "embedding": em_res,
                "rerank": rr_res,
            }
            self._cached_at = time.monotonic()
            self._cached_payload = payload
            return payload
