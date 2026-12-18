"""Rerank provider supporting DashScope gte-rerank-v2 and OpenAI-compatible /rerank."""
from __future__ import annotations

import asyncio
import time
from typing import Any

import httpx

from app.core.config import Settings, get_settings
from app.providers.base import ProviderError, ProviderUnavailableError


class RerankProvider:
    """Adapter for DashScope text-rerank API and OpenAI-compatible rerank endpoints."""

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
        """Return list of (original_doc_index, relevance_score) sorted descending."""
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
        """Probe rerank endpoint reachability (5s timeout)."""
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
