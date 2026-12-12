"""LLM Provider 抽象：DeepSeek（OpenAI 兼容）＋本地 Echo 降级。

MVP 目标：无 API Key 也能跑通完整问答闭环。
"""
from __future__ import annotations

import json
from typing import Any

import httpx

from app.core.config import get_settings


class LLMProvider:
    """OpenAI 兼容的生成客户端，失败时降级到 echo。"""

    def __init__(self) -> None:
        self.settings = get_settings()

    @property
    def available(self) -> bool:
        return bool(self.settings.deepseek_api_key)

    def generate(self, prompt: str, max_tokens: int | None = None) -> str:
        if not self.available:
            return self._echo(prompt)
        try:
            return self._call_api(prompt, max_tokens or self.settings.gen_max_tokens)
        except Exception:
            # 降级：返回 echo，保证闭环可用
            return self._echo(prompt)

    def _call_api(self, prompt: str, max_tokens: int) -> str:
        url = f"{self.settings.deepseek_base_url.rstrip('/')}/chat/completions"
        payload = {
            "model": self.settings.gen_model,
            "temperature": self.settings.gen_temperature,
            "max_tokens": max_tokens,
            "messages": [
                {"role": "system", "content": "你是一个严格遵守指令的中文问答助手。"},
                {"role": "user", "content": prompt},
            ],
        }
        headers = {
            "Authorization": f"Bearer {self.settings.deepseek_api_key}",
            "Content-Type": "application/json",
        }
        with httpx.Client(timeout=60.0) as client:
            resp = client.post(url, json=payload, headers=headers)
            resp.raise_for_status()
            data = resp.json()
        return data["choices"][0]["message"]["content"]

    @staticmethod
    def _echo(prompt: str) -> str:
        """无 Key 时的确定性占位回答，从 prompt 中抽取证据片段生成。"""
        try:
            context = _extract_context(prompt)
            if context:
                return (
                    "（本地降级模式：未配置 DeepSeek Key，以下为检索证据直出，供验证链路）\n"
                    f"{context}"
                )
        except Exception:
            pass
        return "（本地降级模式）未配置生成模型 Key，无法生成自然语言回答。"


def _extract_context(prompt: str) -> str:
    marker = "【证据片段】"
    if marker not in prompt:
        return ""
    body = prompt.split(marker, 1)[1]
    if "【用户问题】" in body:
        body = body.split("【用户问题】", 1)[0]
    return body.strip()


def extract_json_block(text: str) -> Any:
    """从模型输出中提取 JSON 数组/对象（容错）。"""
    text = text.strip()
    try:
        return json.loads(text)
    except Exception:
        pass
    # 取首尾括号之间的内容
    start = text.find("[")
    end = text.rfind("]")
    if start == -1:
        start = text.find("{")
        end = text.rfind("}")
    if start != -1 and end != -1 and end > start:
        try:
            return json.loads(text[start : end + 1])
        except Exception:
            pass
    return None
