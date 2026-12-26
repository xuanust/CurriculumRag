"""外部模型服务 Provider 公共异常定义。

职责：
- 定义区分可重试网络/限流故障与不可重试配置/参数错误的 `ProviderError`；
- 定义 API Key 缺失场景专用的 `ProviderUnavailableError`。

输入/输出：
- 输入：Provider 名称、错误描述、HTTP 状态码及 `retryable` 标记；
- 输出：供上层重试逻辑与降级门控识别的异常对象。

上下游调用关系：
- 上游：`app.providers.llm` / `embed` / `rerank` 抛出，`ChatPipeline` 等模块捕获降级；
- 下游：无内部依赖。
"""
from __future__ import annotations


class ProviderError(Exception):
    """外部模型 Provider 调用失败时抛出的统一异常。"""

    def __init__(
        self,
        provider: str,
        message: str,
        status_code: int | None = None,
        retryable: bool = False,
    ) -> None:
        super().__init__(message)
        self.provider = provider
        self.message = message
        self.status_code = status_code
        self.retryable = retryable


class ProviderUnavailableError(ProviderError):
    """Provider 未配置可用 API Key 时抛出的不可重试异常。"""

    def __init__(self, provider: str, message: str = "API key not configured") -> None:
        super().__init__(provider, message, status_code=None, retryable=False)
