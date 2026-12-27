"""多轮会话管理器（§4.13）：管理对话会话生命周期、历史窗口截取与消息持久化。

输入：SQLAlchemy 数据库会话、用户 ID、专业/年级与消息内容/核验元数据。
输出：`ChatSession`/`Message` ORM 记录或面向接口的会话列表与消息字典。
上下游：由聊天路由与 `ChatPipeline` 调用，读写 `Session` 与 `Message` 数据表。
"""
from __future__ import annotations

import json
import uuid
from typing import Any

from sqlalchemy.orm import Session as DBSession

from app.core.config import now_iso
from app.db.models import Message, Session as ChatSession


class SessionManager:
    """封装对话会话的增删查及多轮历史窗口管理逻辑。"""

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
        """创建新会话并生成 UUID `session_key` 作为对外标识。"""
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
        """按最近活跃时间倒序列出用户会话，并以首条提问前 18 字生成标题摘要。"""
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
            # 尚无用户提问时回退为“专业 · 入学年月（版本）”占位标题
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
        """删除指定会话记录（依赖 ORM/外键级联清理关联消息）。"""
        db.delete(session)
        db.commit()

    def get_by_key(self, db: DBSession, session_key: str) -> ChatSession | None:
        """按对外 `session_key` 查询会话对象。"""
        return (
            db.query(ChatSession)
            .filter(ChatSession.session_key == session_key)
            .first()
        )

    def get_recent_history(
        self, db: DBSession, session_id: int, limit_turns: int = 5
    ) -> list[dict[str, str]]:
        """获取最近 N 轮（最多 `2 * limit_turns` 条）消息并恢复时间正序，供指代改写使用。"""
        rows = (
            db.query(Message)
            .filter(Message.session_id == session_id)
            .order_by(Message.id.desc())
            .limit(limit_turns * 2)
            .all()
        )
        # SQL 倒序取尾窗口后再反转，避免全量加载长会话消息
        rows.reverse()
        return [{"role": r.role, "content": r.content} for r in rows]

    def get_session_messages(
        self, db: DBSession, session_id: int
    ) -> list[dict[str, Any]]:
        """按时间正序读取会话完整消息列表，并将引用与核验 JSON 字段安全反序列化。"""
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
        """追加一条用户或助手消息，并同步更新会话活跃时间及问答轮次计数。"""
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
        # 仅在写入用户消息时递增轮次计数，一问一答计为 1 轮
        if role == "user":
            session.turn_count = ChatSession.turn_count + 1
        session.last_active_at = ts
        db.commit()
        db.refresh(msg)
        return msg
