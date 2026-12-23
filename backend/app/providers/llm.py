"""DeepSeek / OpenAI-compatible LLM provider with retry, semaphore, and streaming."""
from __future__ import annotations

import asyncio
import json
import time
from collections.abc import AsyncIterator
from dataclasses import dataclass
from typing import Any

import httpx

from app.core.config import Settings, get_settings
from app.core.logging import get_logger
from app.providers.base import ProviderError, ProviderUnavailableError

logger = get_logger(__name__)

_RETRY_DELAYS = (1.0, 3.0)


@dataclass
class LLMResponse:
    content: str
    token_in: int = 0
    token_out: int = 0
    model: str = ""


class LLMProvider:
    """Async + sync client for DeepSeek OpenAI-compatible chat completions."""

    def __init__(
        self,
        settings: Settings | None = None,
        client: httpx.AsyncClient | None = None,
    ) -> None:
        self.settings = settings or get_settings()
        self._external_client = client
        self._semaphore = asyncio.Semaphore(self.settings.max_api_concurrency)

    @property
    def available(self) -> bool:
        return bool(self.settings.deepseek_api_key)

    def _headers(self) -> dict[str, str]:
        return {
            "Authorization": f"Bearer {self.settings.deepseek_api_key}",
            "Content-Type": "application/json",
        }

    def _timeout(self, read_s: float | None = None) -> httpx.Timeout:
        return httpx.Timeout(
            connect=self.settings.llm_timeout_connect,
            read=read_s or self.settings.llm_timeout_read,
            write=15.0,
            pool=5.0,
        )

    async def chat(
        self,
        messages: list[dict[str, str]],
        *,
        model: str | None = None,
        temperature: float | None = None,
        max_tokens: int | None = None,
        timeout_read: float | None = None,
    ) -> LLMResponse:
        """Execute non-streaming chat completion with retries and semaphore."""
        if not self.available:
            raise ProviderUnavailableError("deepseek", "DEEPSEEK_API_KEY 未配置")

        target_model = model or self.settings.gen_model
        url = f"{self.settings.deepseek_base_url.rstrip('/')}/chat/completions"
        payload: dict[str, Any] = {
            "model": target_model,
            "messages": messages,
            "temperature": (
                self.settings.gen_temperature if temperature is None else temperature
            ),
            "top_p": self.settings.gen_top_p,
            "max_tokens": max_tokens or self.settings.gen_max_tokens,
            "stream": False,
        }
        if self.settings.gen_disable_thinking:
            payload["thinking"] = {"type": "disabled"}

        last_err: Exception | None = None
        async with self._semaphore:
            for attempt in range(len(_RETRY_DELAYS) + 1):
                try:
                    if self._external_client is not None:
                        resp = await self._external_client.post(
                            url,
                            headers=self._headers(),
                            json=payload,
                            timeout=self._timeout(timeout_read),
                        )
                    else:
                        async with httpx.AsyncClient(
                            timeout=self._timeout(timeout_read)
                        ) as c:
                            resp = await c.post(url, headers=self._headers(), json=payload)

                    if resp.status_code in (429, 500, 502, 503, 504):
                        raise ProviderError(
                            "deepseek",
                            f"HTTP {resp.status_code}: {resp.text[:200]}",
                            status_code=resp.status_code,
                            retryable=True,
                        )
                    if resp.status_code >= 400:
                        raise ProviderError(
                            "deepseek",
                            f"HTTP {resp.status_code}: {resp.text[:200]}",
                            status_code=resp.status_code,
                            retryable=False,
                        )
                    data = resp.json()
                    choices = data.get("choices") or []
                    if not choices:
                        raise ProviderError("deepseek", "Empty choices in LLM response")
                    content = (choices[0].get("message") or {}).get("content") or ""
                    usage = data.get("usage") or {}
                    return LLMResponse(
                        content=content,
                        token_in=int(usage.get("prompt_tokens") or 0),
                        token_out=int(usage.get("completion_tokens") or 0),
                        model=str(data.get("model") or target_model),
                    )
                except ProviderError as exc:
                    last_err = exc
                    if not exc.retryable or attempt >= len(_RETRY_DELAYS):
                        raise
                    await asyncio.sleep(_RETRY_DELAYS[attempt])
                except (httpx.TimeoutException, httpx.TransportError) as exc:
                    last_err = exc
                    if attempt >= len(_RETRY_DELAYS):
                        raise ProviderError(
                            "deepseek", f"Network/timeout error: {exc}", retryable=True
                        ) from exc
                    await asyncio.sleep(_RETRY_DELAYS[attempt])
        raise ProviderError("deepseek", f"Failed after retries: {last_err}")

    async def stream_chat(
        self,
        messages: list[dict[str, str]],
        *,
        model: str | None = None,
        temperature: float | None = None,
        max_tokens: int | None = None,
        usage_out: dict[str, int] | None = None,
    ) -> AsyncIterator[str]:
        """Stream chat completion tokens; retries before first chunk on 429/5xx."""
        if not self.available:
            raise ProviderUnavailableError("deepseek", "DEEPSEEK_API_KEY 未配置")

        target_model = model or self.settings.gen_model
        url = f"{self.settings.deepseek_base_url.rstrip('/')}/chat/completions"
        payload: dict[str, Any] = {
            "model": target_model,
            "messages": messages,
            "temperature": (
                self.settings.gen_temperature if temperature is None else temperature
            ),
            "top_p": self.settings.gen_top_p,
            "max_tokens": max_tokens or self.settings.gen_max_tokens,
            "stream": True,
            "stream_options": {"include_usage": True},
        }
        if self.settings.gen_disable_thinking:
            payload["thinking"] = {"type": "disabled"}

        async with self._semaphore:
            for attempt in range(len(_RETRY_DELAYS) + 1):
                emitted_any = False
                try:
                    if self._external_client is not None:
                        stream_cm = self._external_client.stream(
                            "POST",
                            url,
                            headers=self._headers(),
                            json=payload,
                            timeout=self._timeout(),
                        )
                        async with stream_cm as resp:
                            async for chunk in self._iter_sse_resp(resp, usage_out):
                                emitted_any = True
                                yield chunk
                        return
                    async with httpx.AsyncClient(timeout=self._timeout()) as c:
                        async with c.stream(
                            "POST", url, headers=self._headers(), json=payload
                        ) as resp:
                            async for chunk in self._iter_sse_resp(resp, usage_out):
                                emitted_any = True
                                yield chunk
                        return
                except ProviderError as exc:
                    if emitted_any or not exc.retryable or attempt >= len(_RETRY_DELAYS):
                        raise
                    await asyncio.sleep(_RETRY_DELAYS[attempt])
                except (httpx.TimeoutException, httpx.TransportError) as exc:
                    if emitted_any or attempt >= len(_RETRY_DELAYS):
                        raise ProviderError(
                            "deepseek", f"Stream error: {exc}", retryable=True
                        ) from exc
                    await asyncio.sleep(_RETRY_DELAYS[attempt])

    async def _iter_sse_resp(
        self, resp: httpx.Response, usage_out: dict[str, int] | None
    ) -> AsyncIterator[str]:
        if resp.status_code in (429, 500, 502, 503, 504):
            body = await resp.aread()
            raise ProviderError(
                "deepseek",
                f"HTTP {resp.status_code}: {body.decode('utf-8', 'ignore')[:200]}",
                status_code=resp.status_code,
                retryable=True,
            )
        if resp.status_code >= 400:
            body = await resp.aread()
            raise ProviderError(
                "deepseek",
                f"HTTP {resp.status_code}: {body.decode('utf-8', 'ignore')[:200]}",
                status_code=resp.status_code,
                retryable=False,
            )
        async for line in resp.aiter_lines():
            if not line or not line.startswith("data:"):
                continue
            raw = line[5:].strip()
            if raw == "[DONE]":
                break
            try:
                obj = json.loads(raw)
            except json.JSONDecodeError:
                continue
            if usage_out is not None and isinstance(obj.get("usage"), dict):
                usage = obj["usage"]
                usage_out["token_in"] = int(usage.get("prompt_tokens") or 0)
                usage_out["token_out"] = int(usage.get("completion_tokens") or 0)
            choices = obj.get("choices") or []
            if not choices:
                continue
            delta = choices[0].get("delta") or {}
            text = delta.get("content")
            if text:
                yield text

    async def probe(self) -> dict[str, Any]:
        """Lightweight reachability check for /api/health/deps."""
        if not self.available:
            return {
                "reachable": False,
                "latency_ms": None,
                "model": self.settings.gen_model,
                "error": "API key not configured",
            }
        t0 = time.perf_counter()
        url = f"{self.settings.deepseek_base_url.rstrip('/')}/models"
        try:
            async with httpx.AsyncClient(timeout=httpx.Timeout(5.0)) as c:
                resp = await c.get(url, headers=self._headers())
            latency = int((time.perf_counter() - t0) * 1000)
            if resp.status_code == 200:
                models = [m.get("id") for m in (resp.json().get("data") or [])]
                return {
                    "reachable": True,
                    "latency_ms": latency,
                    "model": self.settings.gen_model,
                    "model_listed": self.settings.gen_model in models if models else None,
                }
            return {
                "reachable": False,
                "latency_ms": latency,
                "model": self.settings.gen_model,
                "error": f"HTTP {resp.status_code}",
            }
        except Exception as exc:
            return {
                "reachable": False,
                "latency_ms": int((time.perf_counter() - t0) * 1000),
                "model": self.settings.gen_model,
                "error": str(exc),
            }
