"""文本向量化（Embedding）Provider（兼容阿里百炼 DashScope 及通用 `/embeddings` 接口）。

职责：
- 按批次与并发信号量调用云端 Embedding 接口，遇 429/5xx 或网络抖动自动退避重试；
- 对返回向量做 float32 转换与 L2 归一化，供 SQLite BLOB 存储和余弦内积检索；
- 提供 5 秒超时的轻量级连通性探针 `probe()`。

输入/输出：
- 输入：待向量化文本列表或单条查询文本；
- 输出：L2 归一化后的 `np.ndarray`（`float32`）向量列表或探针状态字典。

上下游调用关系：
- 上游：`DocumentAdminService`（入库向量化）、`HybridRetriever`（查询向量化）、`DepsHealthCache`；
- 下游：依赖 `httpx`、`numpy`、`app.core.config.Settings` 与 `app.providers.base`。
"""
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
    """将向量转为 `float32` 并执行 L2 单位化；零向量保持为零以避免除零 NaN。"""
    arr = np.asarray(vec, dtype=np.float32)
    norm = float(np.linalg.norm(arr))
    if norm > 1e-12:
        arr = arr / norm
    return arr


class EmbedProvider:
    """云端 Embedding API 客户端（默认 DashScope `text-embedding-v3`，单批上限 10 条）。"""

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
        """发送单批向量化请求（含信号量限流、429/5xx 退避重试与按 `index` 保序还原）。"""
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
        """分批向量化文本列表并返回 L2 归一化后的 `float32` 向量列表。"""
        if not self.available:
            raise ProviderUnavailableError("embedding", "EMBED_API_KEY / DASHSCOPE_API_KEY 未配置")
        if not texts:
            return []
        # DashScope 兼容接口单批最多 10 条，其他 OpenAI 兼容服务放宽至 32 条
        bs = max(1, min(batch or self.settings.embed_batch_size, 10 if "dashscope" in self.settings.embed_base_url else 32))
        out: list[np.ndarray] = []
        for i in range(0, len(texts), bs):
            # 空白串会被部分云端接口拒绝，替换为单空格占位以保持输出索引对齐
            chunk = [t if t.strip() else " " for t in texts[i : i + bs]]
            out.extend(await self._embed_batch(chunk))
        return out

    async def embed_query(self, text: str) -> np.ndarray:
        """向量化单条查询文本。"""
        vecs = await self.embed([text], batch=1)
        return vecs[0]

    async def probe(self) -> dict[str, Any]:
        """使用极短输入探测 Embedding 接口连通性、延迟与向量维度（5 秒超时）。"""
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
