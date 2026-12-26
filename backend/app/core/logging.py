"""带敏感信息脱敏过滤的日志配置模块。

职责：
- 通过正则与 `logging.Filter` 在输出前掩码 `sk-...` API Key 与 `Bearer ...` 令牌；
- 为各模块提供统一格式、防重复挂载 handler 的 Logger 获取函数。

输入/输出：
- 输入：日志记录器名称与原始日志消息/参数；
- 输出：挂载了 `SecretRedactingFilter` 的标准 `logging.Logger` 实例。

上下游调用关系：
- 上游：`app.core.config`、`app.core.pipeline`、`app.providers.llm` 等需要日志的模块；
- 下游：纯标准库模块（`logging`、`re`）。
"""
from __future__ import annotations

import logging
import re

_SECRET_RE = re.compile(
    r"(sk-[A-Za-z0-9_-]{8,}|Bearer\s+[A-Za-z0-9._-]{8,})",
    re.IGNORECASE,
)


def redact_secrets(text: str) -> str:
    """将日志文本中的 API Key 与 Bearer 令牌截断掩码，仅保留前 6 个字符。"""
    return _SECRET_RE.sub(lambda m: m.group(0)[:6] + "****", text)


class SecretRedactingFilter(logging.Filter):
    """在日志记录发出前清洗 `msg` 与格式化参数（`args`）中的敏感凭证。"""

    def filter(self, record: logging.LogRecord) -> bool:
        if isinstance(record.msg, str):
            record.msg = redact_secrets(record.msg)
        if record.args:
            if isinstance(record.args, tuple):
                record.args = tuple(
                    redact_secrets(a) if isinstance(a, str) else a for a in record.args
                )
            elif isinstance(record.args, dict):
                record.args = {
                    k: redact_secrets(v) if isinstance(v, str) else v
                    for k, v in record.args.items()
                }
        return True


def get_logger(name: str) -> logging.Logger:
    """创建或复用挂载了脱敏过滤器的模块级 Logger（关闭 propagate 防止重复打印）。"""
    logger = logging.getLogger(name)
    if not logger.handlers:
        handler = logging.StreamHandler()
        handler.setFormatter(
            logging.Formatter("%(asctime)s [%(levelname)s] %(name)s: %(message)s")
        )
        handler.addFilter(SecretRedactingFilter())
        logger.addHandler(handler)
        logger.setLevel(logging.INFO)
        logger.propagate = False
    return logger
