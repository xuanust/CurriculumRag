"""Chat and session endpoints (§5.3.1–5.3.3)."""
from __future__ import annotations

from fastapi import APIRouter, Depends
from fastapi.responses import StreamingResponse
from sqlalchemy.orm import Session

from app.api.deps import ServiceRegistry, get_registry
from app.core.errors import AppError
from app.db.session import get_db
from app.modules.version.resolver import VersionResolver
from app.schemas.chat import (
    ChatQueryRequest,
    CreateSessionRequest,
    CreateSessionResponse,
    MessageItem,
    SessionDetailResponse,
    VersionRuleItem,
)

router = APIRouter(prefix="/api/chat", tags=["chat"])


@router.post("/sessions", response_model=CreateSessionResponse)
def create_session(
    req: CreateSessionRequest,
    db: Session = Depends(get_db),
    reg: ServiceRegistry = Depends(get_registry),
) -> CreateSessionResponse:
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
    db: Session = Depends(get_db),
    reg: ServiceRegistry = Depends(get_registry),
) -> SessionDetailResponse:
    sess = reg.pipeline.sessions.get_by_key(db, key)
    if not sess:
        raise AppError(
            code="SESSION_NOT_FOUND",
            message=f"会话 {key} 不存在",
            status_code=404,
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


@router.post("/query")
async def chat_query(
    req: ChatQueryRequest,
    db: Session = Depends(get_db),
    reg: ServiceRegistry = Depends(get_registry),
) -> StreamingResponse:
    return StreamingResponse(
        reg.pipeline.run_stream(db, req),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "X-Accel-Buffering": "no",
        },
    )
