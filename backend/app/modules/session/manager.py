"""Multi-turn SessionManager (§4.13)."""
from __future__ import annotations

import json
import uuid
from typing import Any

from sqlalchemy.orm import Session as DBSession

from app.core.config import now_iso
from app.db.models import Message, Session as ChatSession


class SessionManager:
    """Manages chat sessions and conversation history windows."""

    def create_session(
        self,
        db: DBSession,
        *,
        major: str,
        enrollment_ym: str | None,
        grade: int | None,
        client_label: str | None = None,
        user_id: int | None = None,
    ) -> ChatSession:
        ts = now_iso()
        sess = ChatSession(
            session_key=str(uuid.uuid4()),
            user_id=user_id,
            major=major,
            enrollment_ym=enrollment_ym,
            grade=grade,
            client_label=client_label,
            turn_count=0,
            created_at=ts,
            last_active_at=ts,
        )
        db.add(sess)
        db.commit()
        db.refresh(sess)
        return sess

    def list_user_sessions(
        self, db: DBSession, user_id: int, limit: int = 30
    ) -> list[dict[str, Any]]:
        first_message = (
            db.query(Message.content)
            .filter(Message.session_id == ChatSession.id, Message.role == "user")
            .order_by(Message.id.asc())
            .limit(1)
            .correlate(ChatSession)
            .scalar_subquery()
        )
        sessions = (
            db.query(ChatSession, first_message)
            .filter(ChatSession.user_id == user_id)
            .order_by(ChatSession.last_active_at.desc(), ChatSession.id.desc())
            .limit(limit)
            .all()
        )
        out: list[dict[str, Any]] = []
        for s, first_msg in sessions:
            txt = (first_msg or "").strip()
            if txt:
                short = f"{txt[:18]}…" if len(txt) > 18 else txt
                title = f"{short} ({s.grade or ''}版)"
            else:
                title = f"{s.major} · {s.enrollment_ym or ''}（{s.grade or '-'}版）"
            out.append(
                {
                    "session_key": s.session_key,
                    "major": s.major,
                    "enrollment_ym": s.enrollment_ym,
                    "grade": s.grade,
                    "title": title,
                    "turn_count": s.turn_count,
                    "created_at": s.created_at,
                    "last_active_at": s.last_active_at,
                }
            )
        return out

    def delete_session(self, db: DBSession, session: ChatSession) -> None:
        db.delete(session)
        db.commit()

    def get_by_key(self, db: DBSession, session_key: str) -> ChatSession | None:
        return (
            db.query(ChatSession)
            .filter(ChatSession.session_key == session_key)
            .first()
        )

    def get_recent_history(
        self, db: DBSession, session_id: int, limit_turns: int = 5
    ) -> list[dict[str, str]]:
        rows = (
            db.query(Message)
            .filter(Message.session_id == session_id)
            .order_by(Message.id.desc())
            .limit(limit_turns * 2)
            .all()
        )
        rows.reverse()
        return [{"role": r.role, "content": r.content} for r in rows]

    def get_session_messages(
        self, db: DBSession, session_id: int
    ) -> list[dict[str, Any]]:
        rows = (
            db.query(Message)
            .filter(Message.session_id == session_id)
            .order_by(Message.id.asc())
            .all()
        )
        out: list[dict[str, Any]] = []
        for m in rows:
            citations = []
            verify = None
            if m.citations_json:
                try:
                    citations = json.loads(m.citations_json)
                except json.JSONDecodeError:
                    citations = []
            if m.verify_json:
                try:
                    verify = json.loads(m.verify_json)
                except json.JSONDecodeError:
                    verify = None
            out.append(
                {
                    "id": m.id,
                    "role": m.role,
                    "content": m.content,
                    "rewritten_query": m.rewritten_query,
                    "intent": m.intent,
                    "status": m.status,
                    "refusal_code": m.refusal_code,
                    "citations": citations,
                    "verify": verify,
                    "latency_ms": m.latency_ms,
                    "created_at": m.created_at,
                }
            )
        return out

    def append_message(
        self,
        db: DBSession,
        *,
        session: ChatSession,
        role: str,
        content: str,
        rewritten_query: str | None = None,
        intent: str | None = None,
        citations: list[dict[str, Any]] | None = None,
        verify: dict[str, Any] | None = None,
        status: str = "answered",
        refusal_code: str | None = None,
        latency_ms: int | None = None,
        token_in: int | None = None,
        token_out: int | None = None,
    ) -> Message:
        ts = now_iso()
        msg = Message(
            session_id=session.id,
            role=role,
            content=content,
            rewritten_query=rewritten_query,
            intent=intent,
            citations_json=json.dumps(citations, ensure_ascii=False)
            if citations is not None
            else None,
            verify_json=json.dumps(verify, ensure_ascii=False)
            if verify is not None
            else None,
            status=status,
            refusal_code=refusal_code,
            latency_ms=latency_ms,
            token_in=token_in,
            token_out=token_out,
            created_at=ts,
        )
        db.add(msg)
        if role == "user":
            session.turn_count = ChatSession.turn_count + 1
        session.last_active_at = ts
        db.commit()
        db.refresh(msg)
        return msg
