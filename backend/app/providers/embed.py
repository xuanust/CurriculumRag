"""Embedding provider (Alibaba DashScope OpenAI-compatible & general /embeddings)."""
from __future__ import annotations

import asyncio
import time
from typing import Any

import httpx
import numpy as np

from app.core.config import Settings, get_settings
from app.providers.base import ProviderError, ProviderUnavailableError

_RETRY_DELAYS = (1.0, 3.0)


def l2_normalize(vec: list[float] | np.ndarray) -> np.ndarray:
    """Convert to float32 and L2-normalize; zero vectors stay zero safely."""
    arr = np.asarray(vec, dtype=np.float32)
    norm = float(np.linalg.norm(arr))
    if norm > 1e-12:
        arr = arr / norm
    return arr


class EmbedProvider:
    """Client for cloud embedding APIs (default DashScope text-embedding-v3, batch<=10)."""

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
        return self.settings.effective_embed_api_key

    @property
    def available(self) -> bool:
        return bool(self.api_key)

    def _headers(self) -> dict[str, str]:
        return {
            "Authorization": f"Bearer {self.api_key}",
            "Content-Type": "application/json",
        }

    def _endpoint(self) -> str:
        base = self.settings.embed_base_url.rstrip("/")
        if base.endswith("/embeddings"):
            return base
        return f"{base}/embeddings"

    async def _embed_batch(self, batch_texts: list[str]) -> list[np.ndarray]:
        payload: dict[str, Any] = {
            "model": self.settings.embed_model,
            "input": batch_texts,
        }
        if "text-embedding-v" in self.settings.embed_model and self.settings.embed_dim:
            payload["dimensions"] = self.settings.embed_dim

        url = self._endpoint()
        timeout = httpx.Timeout(self.settings.embed_timeout)
        last_err: Exception | None = None

        async with self._semaphore:
            for attempt in range(len(_RETRY_DELAYS) + 1):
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
                            "embedding",
                            f"HTTP {resp.status_code}: {resp.text[:200]}",
                            status_code=resp.status_code,
                            retryable=True,
                        )
                    if resp.status_code >= 400:
                        raise ProviderError(
                            "embedding",
                            f"HTTP {resp.status_code}: {resp.text[:200]}",
                            status_code=resp.status_code,
                            retryable=False,
                        )
                    data = resp.json()
                    items = sorted(data.get("data") or [], key=lambda x: x.get("index", 0))
                    if len(items) != len(batch_texts):
                        raise ProviderError(
                            "embedding",
                            f"Returned {len(items)} embeddings for {len(batch_texts)} inputs",
                        )
                    return [l2_normalize(item["embedding"]) for item in items]
                except ProviderError as exc:
                    last_err = exc
                    if not exc.retryable or attempt >= len(_RETRY_DELAYS):
                        raise
                    await asyncio.sleep(_RETRY_DELAYS[attempt])
                except (httpx.TimeoutException, httpx.TransportError) as exc:
                    last_err = exc
                    if attempt >= len(_RETRY_DELAYS):
                        raise ProviderError(
                            "embedding", f"Network/timeout error: {exc}", retryable=True
                        ) from exc
                    await asyncio.sleep(_RETRY_DELAYS[attempt])
        raise ProviderError("embedding", f"Failed after retries: {last_err}")

    async def embed(
        self, texts: list[str], *, batch: int | None = None
    ) -> list[np.ndarray]:
        """Embed a list of texts in batches, returning L2-normalized float32 arrays."""
        if not self.available:
            raise ProviderUnavailableError("embedding", "EMBED_API_KEY / DASHSCOPE_API_KEY 未配置")
        if not texts:
            return []
        bs = max(1, min(batch or self.settings.embed_batch_size, 10 if "dashscope" in self.settings.embed_base_url else 32))
        out: list[np.ndarray] = []
        for i in range(0, len(texts), bs):
            chunk = [t if t.strip() else " " for t in texts[i : i + bs]]
            out.extend(await self._embed_batch(chunk))
        return out

    async def embed_query(self, text: str) -> np.ndarray:
        """Embed a single query string."""
        vecs = await self.embed([text], batch=1)
        return vecs[0]

    async def probe(self) -> dict[str, Any]:
        """Probe embedding API reachability with a tiny input (5s timeout)."""
        if not self.available:
            return {
                "reachable": False,
                "latency_ms": None,
                "model": self.settings.embed_model,
                "error": "API key not configured",
            }
        t0 = time.perf_counter()
        payload: dict[str, Any] = {
            "model": self.settings.embed_model,
            "input": ["ping"],
        }
        if "text-embedding-v" in self.settings.embed_model and self.settings.embed_dim:
            payload["dimensions"] = self.settings.embed_dim
        try:
            async with httpx.AsyncClient(timeout=httpx.Timeout(5.0)) as c:
                resp = await c.post(self._endpoint(), headers=self._headers(), json=payload)
            latency = int((time.perf_counter() - t0) * 1000)
            if resp.status_code == 200:
                items = resp.json().get("data") or []
                dim = len(items[0]["embedding"]) if items else None
                return {
                    "reachable": True,
                    "latency_ms": latency,
                    "model": self.settings.embed_model,
                    "dim": dim,
                }
            return {
                "reachable": False,
                "latency_ms": latency,
                "model": self.settings.embed_model,
                "error": f"HTTP {resp.status_code}: {resp.text[:120]}",
            }
        except Exception as exc:
            return {
                "reachable": False,
                "latency_ms": int((time.perf_counter() - t0) * 1000),
                "model": self.settings.embed_model,
                "error": str(exc),
            }
