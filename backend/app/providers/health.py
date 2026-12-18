"""60s-cached external dependency probe for /api/health/deps."""
from __future__ import annotations

import asyncio
import time
from typing import Any

from app.providers.embed import EmbedProvider
from app.providers.llm import LLMProvider
from app.providers.rerank import RerankProvider


class DepsHealthCache:
    """Caches external provider probes for ttl_seconds (default 60s)."""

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
