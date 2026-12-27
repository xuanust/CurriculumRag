"""对话会话管理与流式问答 SSE 接口（§5.3.1–5.3.3）。

职责：
- 提供当前用户会话列表、创建（支持 `enrollment_ym` 映射培养方案版本）、历史详情查询与删除；
- 校验会话归属权（防止越权读取/删除/续聊他人会话）；
- `POST /api/chat/query` 返回 `text/event-stream`，并将 `student_hash` 强制绑定至当前登录用户。

输入/输出：
- 输入：会话参数或 `ChatQueryRequest` 提问请求体及 JWT 鉴权用户；
- 输出：会话 CRUD 响应模型或 SSE 流（`meta` / `delta` / `verify` / `citations` / `refusal` / `done`）。

上下游调用关系：
- 上游：`app.main` 挂载于 `/api/chat`，前端对话工作台调用；
- 下游：调用 `VersionResolver` 与 `ServiceRegistry.pipeline`（`ChatPipeline` + `SessionManager`）。
"""
from __future__ import annotations

from fastapi import APIRouter, Depends
from fastapi.responses import StreamingResponse
from sqlalchemy.orm import Session

from app.api.deps import ServiceRegistry, get_registry
from app.core.auth import require_user
from app.core.errors import AppError
from app.db.models import User
from app.db.session import get_db, get_session_factory
from app.modules.version.resolver import VersionResolver
from app.schemas.chat import (
    ChatQueryRequest,
    CreateSessionRequest,
    CreateSessionResponse,
    MessageItem,
    SessionDetailResponse,
    SessionListItem,
    VersionRuleItem,
)

router = APIRouter(prefix="/api/chat", tags=["chat"])


@router.get("/sessions", response_model=list[SessionListItem])
def list_sessions(
    current_user: User = Depends(require_user),
    db: Session = Depends(get_db),
    reg: ServiceRegistry = Depends(get_registry),
) -> list[SessionListItem]:
    """列出当前登录用户自己的全部历史会话摘要。"""
    items = reg.pipeline.sessions.list_user_sessions(db, current_user.id)
    return [SessionListItem(**item) for item in items]


@router.post("/sessions", response_model=CreateSessionResponse)
def create_session(
    req: CreateSessionRequest,
    current_user: User = Depends(require_user),
    db: Session = Depends(get_db),
    reg: ServiceRegistry = Depends(get_registry),
) -> CreateSessionResponse:
    """创建新会话；若提供 `enrollment_ym` 则自动映射至适用培养方案年级，否则默认最新版本。"""
    vr = VersionResolver()
    versions = vr.available_versions(db, req.major, include_unanswerable=False)
    avail_grades = [v["grade"] for v in versions]
    version_rules = [
        VersionRuleItem(
            grade=v["grade"],
            effective_from_ym=v["effective_from_ym"],
            doc_code=v["doc_code"],
            title=v["title"],
        )
        for v in versions
    ]

    resolved_grade = req.grade
    if req.enrollment_ym:
        mapped_g, err = vr.map_enrollment_ym_to_grade(db, req.enrollment_ym, req.major)
        if mapped_g is None:
            raise AppError(
                code="R_VERSION_MISSING",
                message=err or f"入学年月 {req.enrollment_ym} 无对应培养方案",
                status_code=422,
                detail={"enrollment_ym": req.enrollment_ym, "available_grades": avail_grades},
            )
        resolved_grade = mapped_g
    elif resolved_grade is None and avail_grades:
        resolved_grade = avail_grades[-1]

    sess = reg.pipeline.sessions.create_session(
        db,
        major=req.major,
        enrollment_ym=req.enrollment_ym,
        grade=resolved_grade,
        client_label=req.client_label,
        user_id=current_user.id,
    )
    return CreateSessionResponse(
        session_key=sess.session_key,
        major=sess.major,
        enrollment_ym=sess.enrollment_ym,
        grade=sess.grade,
        available_grades=avail_grades,
        version_rules=version_rules,
        created_at=sess.created_at,
    )


@router.get("/sessions/{key}", response_model=SessionDetailResponse)
def get_session_detail(
    key: str,
    current_user: User = Depends(require_user),
    db: Session = Depends(get_db),
    reg: ServiceRegistry = Depends(get_registry),
) -> SessionDetailResponse:
    """获取指定会话的元信息与全部历史消息（校验会话归属当前用户）。"""
    sess = reg.pipeline.sessions.get_by_key(db, key)
    if not sess:
        raise AppError(
            code="SESSION_NOT_FOUND",
            message=f"会话 {key} 不存在",
            status_code=404,
        )
    if sess.user_id != current_user.id:
        raise AppError(
            code="FORBIDDEN",
            message="无权访问该会话",
            status_code=403,
        )
    msgs = reg.pipeline.sessions.get_session_messages(db, sess.id)
    return SessionDetailResponse(
        session_key=sess.session_key,
        major=sess.major,
        enrollment_ym=sess.enrollment_ym,
        grade=sess.grade,
        turn_count=sess.turn_count,
        messages=[MessageItem(**m) for m in msgs],
    )


@router.delete("/sessions/{key}")
def delete_session(
    key: str,
    current_user: User = Depends(require_user),
    db: Session = Depends(get_db),
    reg: ServiceRegistry = Depends(get_registry),
) -> dict[str, str]:
    """删除当前用户拥有的指定会话及其级联消息。"""
    sess = reg.pipeline.sessions.get_by_key(db, key)
    if not sess:
        raise AppError(
            code="SESSION_NOT_FOUND",
            message=f"会话 {key} 不存在",
            status_code=404,
        )
    if sess.user_id != current_user.id:
        raise AppError(
            code="FORBIDDEN",
            message="无权访问该会话",
            status_code=403,
        )
    reg.pipeline.sessions.delete_session(db, sess)
    return {"deleted": key}


@router.post("/query")
async def chat_query(
    req: ChatQueryRequest,
    current_user: User = Depends(require_user),
    db: Session = Depends(get_db),
    reg: ServiceRegistry = Depends(get_registry),
) -> StreamingResponse:
    """执行流式 RAG 问答，以 SSE 实时推送元数据、答案分片、核验结果与引用卡片。"""
    if req.session_key:
        sess = reg.pipeline.sessions.get_by_key(db, req.session_key)
        if sess is None:
            raise AppError("SESSION_NOT_FOUND", "会话不存在或已删除", 404)
        if sess.user_id != current_user.id:
            raise AppError(
                code="FORBIDDEN",
                message="无权访问该会话",
                status_code=403,
            )
    # 安全隔离：若前端勾选携带个人学分上下文，后端强制重写 student_hash 为当前用户 ID，忽略客户端伪造值
    if req.options.student_hash:
        req.options.student_hash = f"uid_{current_user.id}"
    user_id = current_user.id
    factory = get_session_factory()

    async def events():
        # Streaming can outlive the request dependency, including on disconnect.
        with factory() as stream_db:
            async for event in reg.pipeline.run_stream(stream_db, req, user_id=user_id):
                yield event

    return StreamingResponse(
        events(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            # 禁用 Nginx 等反向代理缓冲，保证 SSE token 实时推送到浏览器
            "X-Accel-Buffering": "no",
        },
    )
