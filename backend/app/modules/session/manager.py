"""会话管理：读写 sessions / messages。"""
from __future__ import annotations

import uuid

from app.db.models import Message, Session


def create_session(s: object, grade: int | None = None) -> Session:
    sess = Session(session_key=uuid.uuid4().hex, grade=grade)
    s.add(sess)
    s.commit()
    return sess


def get_session(s: object, session_key: str | None, grade: int | None = None) -> Session:
    if session_key:
        sess = s.query(Session).filter(Session.session_key == session_key).first()
        if sess:
            return sess
    return create_session(s, grade)


def recent_history(s: object, session: Session, limit: int = 6) -> list[dict]:
    rows = (
        s.query(Message)
        .filter(Message.session_id == session.id)
        .order_by(Message.id.desc())
        .limit(limit)
        .all()
    )
    return [{"role": m.role, "content": m.content} for m in reversed(rows)]
