"""跨路由共享的通用 Pydantic 错误响应模型。

职责：
- 与 `app.core.errors.AppError.to_payload()` 对齐，描述统一 JSON 错误信封结构（供 OpenAPI 文档使用）。

输入/输出：
- 输出：`ErrorBody` 与 `ErrorResponse` 模型。

上下游调用关系：
- 上游：OpenAPI Schema 生成或统一错误处理引用；
- 下游：依赖 Pydantic `BaseModel`。
"""
from __future__ import annotations

from typing import Any

from pydantic import BaseModel, Field


class ErrorBody(BaseModel):
    """统一错误详情对象（错误码、中文提示、扩展信息与链路追踪 ID）。"""
    code: str
    message: str
    detail: dict[str, Any] = Field(default_factory=dict)
    trace_id: str


class ErrorResponse(BaseModel):
    """标准 API 错误信封响应模型。"""
    error: ErrorBody
