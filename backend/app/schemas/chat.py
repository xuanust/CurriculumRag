"""对话会话与问答请求的 Pydantic 模型（§5.3.1–5.3.3）。

职责：
- 定义会话创建（含 `enrollment_ym` 的 `YYYY-MM` 格式校验）、版本映射规则、问答参数与历史消息详情模型。

输入/输出：
- 输入：对话与会话管理 API JSON 载荷；
- 输出：规范化后的请求/响应 DTO 对象（如月份补零为 `YYYY-MM`）。

上下游调用关系：
- 上游：`app.api.routes_chat`、`app.core.pipeline`、`app.cli.cmd_ask`；
- 下游：依赖 Pydantic `BaseModel` 与 `field_validator`。
"""
from __future__ import annotations

from typing import Any

from pydantic import BaseModel, Field, field_validator


class CreateSessionRequest(BaseModel):
    """创建会话请求体（支持传入入学年月以自动匹配对应培养方案年级）。"""
    major: str = "软件工程"
    enrollment_ym: str | None = Field(
        default=None, description="学生入学年月 YYYY-MM，如 2023-09"
    )
    grade: int | None = Field(default=None, description="可选显式指定方案年份")
    client_label: str | None = None

    @field_validator("enrollment_ym")
    @classmethod
    def _validate_ym(cls, v: str | None) -> str | None:
        """校验入学年月格式并标准化补零为 `YYYY-MM`（月份 01–12）。"""
        if v is None or v == "":
            return None
        parts = v.strip().split("-")
        if len(parts) != 2 or not parts[0].isdigit() or not parts[1].isdigit():
            raise ValueError("enrollment_ym 必须为 YYYY-MM 格式")
        m = int(parts[1])
        if not 1 <= m <= 12:
            raise ValueError("enrollment_ym 月份必须在 01–12 之间")
        return f"{int(parts[0]):04d}-{m:02d}"


class VersionRuleItem(BaseModel):
    """培养方案版本与生效年月映射规则项。"""
    grade: int
    effective_from_ym: str | None = None
    doc_code: str
    title: str


class CreateSessionResponse(BaseModel):
    """创建会话响应体（返回可用年级及版本生效规则清单）。"""
    session_key: str
    major: str
    enrollment_ym: str | None = None
    grade: int | None = None
    available_grades: list[int]
    version_rules: list[VersionRuleItem] = Field(default_factory=list)
    created_at: str


class ChatQueryOptions(BaseModel):
    """单轮问答可选运行参数（召回量、仅返回证据、调试输出及个人学分上下文开关）。"""
    top_k: int = Field(default=30, ge=1, le=100)
    include_evidence_only: bool = False
    debug: bool = False
    student_hash: str | None = None


class ChatQueryRequest(BaseModel):
    """流式问答请求体（问题长度限制 1–2000 字符）。"""
    session_key: str | None = None
    question: str = Field(..., min_length=1, max_length=2000, pattern=r"\S")
    major: str | None = None
    enrollment_ym: str | None = None
    grade: int | None = None
    options: ChatQueryOptions = Field(default_factory=ChatQueryOptions)


class MessageItem(BaseModel):
    """会话历史消息展示项（含引用卡片与核验详情）。"""
    id: int
    role: str
    content: str
    rewritten_query: str | None = None
    intent: str | None = None
    status: str
    refusal_code: str | None = None
    citations: list[dict[str, Any]] = Field(default_factory=list)
    verify: dict[str, Any] | None = None
    latency_ms: int | None = None
    created_at: str


class SessionListItem(BaseModel):
    """侧边栏会话列表摘要项。"""
    session_key: str
    major: str
    enrollment_ym: str | None = None
    grade: int | None = None
    title: str
    turn_count: int
    created_at: str
    last_active_at: str


class SessionDetailResponse(BaseModel):
    """单个会话详情及完整消息历史响应。"""
    session_key: str
    major: str
    enrollment_ym: str | None = None
    grade: int | None = None
    turn_count: int
    messages: list[MessageItem]
