"""重排（Rerank）Provider，适配阿里百炼 `gte-rerank-v2` 与 OpenAI 兼容 `/rerank` 接口。

职责：
- 根据 `rerank_provider` 配置组装与解析 DashScope 或通用 Rerank 请求/响应；
- 提供信号量限流、单次重试及降序截断 `top_n` 结果，以及 5 秒超时健康探针。

输入/输出：
- 输入：查询文本、候选文档文本列表与 `top_n`；
- 输出：按相关度降序排列的 `(原始索引, relevance_score)` 元组列表或探针字典。

上下游调用关系：
- 上游：`app.modules.reranker.reranker.Reranker` 与 `DepsHealthCache`；
- 下游：依赖 `httpx`、`app.core.config.Settings` 与 `app.providers.base`。
"""
from __future__ import annotations

import asyncio
import time
from typing import Any

import httpx

from app.core.config import Settings, get_settings
from app.providers.base import ProviderError, ProviderUnavailableError


class RerankProvider:
    """DashScope `text-rerank` 与 OpenAI 兼容 `/rerank` 端点统一适配器。"""

    def __init__(
        self,
        settings: Settings | None = None,
        client: httpx.AsyncClient | None = None,
    ) -> None:
        self.settings = settings or get_settings()
        self._external_client = client
        self._semaphore = asyncio.Semaphore(self.settings.max_api_concurrency)

    @property
    def api_key(self) -> str:
        return self.settings.effective_rerank_api_key

    @property
    def available(self) -> bool:
        return bool(self.api_key)

    def _headers(self) -> dict[str, str]:
        return {
            "Authorization": f"Bearer {self.api_key}",
            "Content-Type": "application/json",
        }

    def _build_request(self, query: str, docs: list[str], top_n: int) -> tuple[str, dict[str, Any]]:
        """按配置的 `rerank_provider` 类型构建请求 URL 与 JSON 载荷。"""
        if self.settings.rerank_provider == "dashscope":
            return (
                self.settings.rerank_base_url,
                {
                    "model": self.settings.rerank_model,
                    "input": {"query": query, "documents": docs},
                    "parameters": {"top_n": top_n, "return_documents": False},
                },
            )
        base = self.settings.rerank_base_url.rstrip("/")
        url = base if base.endswith("/rerank") else f"{base}/rerank"
        return (
            url,
            {
                "model": self.settings.rerank_model,
                "query": query,
                "documents": docs,
                "top_n": top_n,
            },
        )

    def _parse_response(self, data: dict[str, Any]) -> list[tuple[int, float]]:
        """从 DashScope（`output.results`）或兼容接口（`results`）提取 `(index, score)`。"""
        if self.settings.rerank_provider == "dashscope":
            results = (data.get("output") or {}).get("results") or []
        else:
            results = data.get("results") or []
        return [
            (int(item["index"]), float(item["relevance_score"]))
            for item in results
            if "index" in item and "relevance_score" in item
        ]

    async def rerank(
        self, query: str, docs: list[str], *, top_n: int = 6
    ) -> list[tuple[int, float]]:
        """调用重排接口并返回按相关性分降序排列的 `(原始文档索引, score)`（最多 `top_n` 条）。"""
        if not self.available:
            raise ProviderUnavailableError("rerank", "RERANK_API_KEY / DASHSCOPE_API_KEY 未配置")
        if not docs:
            return []

        n = min(top_n, len(docs))
        url, payload = self._build_request(query, docs, n)
        timeout = httpx.Timeout(self.settings.rerank_timeout)

        async with self._semaphore:
            for attempt in range(2):
                try:
                    if self._external_client is not None:
                        resp = await self._external_client.post(
                            url, headers=self._headers(), json=payload, timeout=timeout
                        )
                    else:
                        async with httpx.AsyncClient(timeout=timeout) as c:
                            resp = await c.post(url, headers=self._headers(), json=payload)

                    if resp.status_code in (429, 500, 502, 503, 504):
                        raise ProviderError(
                            "rerank",
                            f"HTTP {resp.status_code}: {resp.text[:200]}",
                            status_code=resp.status_code,
                            retryable=True,
                        )
                    if resp.status_code >= 400:
                        raise ProviderError(
                            "rerank",
                            f"HTTP {resp.status_code}: {resp.text[:200]}",
                            status_code=resp.status_code,
                            retryable=False,
                        )
                    parsed = self._parse_response(resp.json())
                    parsed.sort(key=lambda x: x[1], reverse=True)
                    return parsed[:n]
                except ProviderError as exc:
                    if not exc.retryable or attempt >= 1:
                        raise
                    await asyncio.sleep(1.0)
                except (httpx.TimeoutException, httpx.TransportError) as exc:
                    if attempt >= 1:
                        raise ProviderError(
                            "rerank", f"Network/timeout error: {exc}", retryable=True
                        ) from exc
                    await asyncio.sleep(1.0)
        return []

    async def probe(self) -> dict[str, Any]:
        """使用单条最小样例探测 Rerank 服务连通性与延迟（5 秒超时）。"""
        if not self.available:
            return {
                "reachable": False,
                "latency_ms": None,
                "model": self.settings.rerank_model,
                "error": "API key not configured",
            }
        t0 = time.perf_counter()
        url, payload = self._build_request("学分", ["课程学分4.0"], 1)
        try:
            async with httpx.AsyncClient(timeout=httpx.Timeout(5.0)) as c:
                resp = await c.post(url, headers=self._headers(), json=payload)
            latency = int((time.perf_counter() - t0) * 1000)
            if resp.status_code == 200:
                return {
                    "reachable": True,
                    "latency_ms": latency,
                    "model": self.settings.rerank_model,
                }
            return {
                "reachable": False,
                "latency_ms": latency,
                "model": self.settings.rerank_model,
                "error": f"HTTP {resp.status_code}: {resp.text[:120]}",
            }
        except Exception as exc:
            return {
                "reachable": False,
                "latency_ms": int((time.perf_counter() - t0) * 1000),
                "model": self.settings.rerank_model,
                "error": str(exc),
            }
