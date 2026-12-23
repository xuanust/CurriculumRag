"""JWT token issuance, verification, and role-based FastAPI dependencies."""
from __future__ import annotations

import time

import jwt
from fastapi import Depends, Header, Query
from sqlalchemy.orm import Session

from app.core.config import Settings, get_settings
from app.core.errors import AppError
from app.db.models import User
from app.db.session import get_db

JWT_ALGORITHM = "HS256"


def create_access_token(
    user: User,
    *,
    remember_me: bool = False,
    settings: Settings | None = None,
) -> tuple[str, int]:
    """Sign an HS256 JWT bound to user.token_version and return (token, ttl_seconds)."""
    cfg = settings or get_settings()
    ttl = (
        cfg.jwt_remember_days * 86400
        if remember_me
        else cfg.jwt_expire_hours * 3600
    )
    now_ts = int(time.time())
    payload = {
        "sub": str(user.id),
        "username": user.username,
        "role": user.role,
        "tv": user.token_version,
        "iat": now_ts,
        "exp": now_ts + ttl,
    }
    token = jwt.encode(payload, cfg.effective_jwt_secret, algorithm=JWT_ALGORITHM)
    return token, ttl


def decode_and_load_user(token: str, db: Session, settings: Settings) -> User:
    """Verify JWT signature/expiry, active flag, and token_version against SQLite."""
    try:
        payload = jwt.decode(
            token,
            settings.effective_jwt_secret,
            algorithms=[JWT_ALGORITHM],
        )
        user_id = int(payload["sub"])
    except jwt.ExpiredSignatureError as exc:
        raise AppError(
            code="TOKEN_EXPIRED",
            message="登录已过期，请重新登录",
            status_code=401,
        ) from exc
    except (jwt.InvalidTokenError, KeyError, TypeError, ValueError) as exc:
        raise AppError(
            code="UNAUTHORIZED",
            message="登录令牌无效，请重新登录",
            status_code=401,
        ) from exc

    user = db.query(User).filter(User.id == user_id).first()
    if user is None:
        raise AppError(
            code="UNAUTHORIZED",
            message="用户不存在或已被移除，请重新登录",
            status_code=401,
        )
    if user.is_active != 1:
        raise AppError(
            code="ACCOUNT_DISABLED",
            message="该账号已被禁用，请联系主管理员",
            status_code=401,
        )
    if payload.get("tv") != user.token_version:
        raise AppError(
            code="TOKEN_REVOKED",
            message="登录状态已失效，请重新登录",
            status_code=401,
        )
    return user


def _extract_bearer(authorization: str | None) -> str:
    if not authorization or not authorization.lower().startswith("bearer "):
        raise AppError(
            code="UNAUTHORIZED",
            message="请先登录后再访问",
            status_code=401,
        )
    token = authorization[7:].strip()
    if not token:
        raise AppError(
            code="UNAUTHORIZED",
            message="请先登录后再访问",
            status_code=401,
        )
    return token


def require_user(
    authorization: str | None = Header(default=None),
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_settings),
) -> User:
    """Require any authenticated active user (user, admin, or super_admin)."""
    token = _extract_bearer(authorization)
    return decode_and_load_user(token, db, settings)


def require_user_or_query_token(
    authorization: str | None = Header(default=None),
    token: str | None = Query(default=None),
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_settings),
) -> User:
    """Accept Bearer header or ?token= query param (for inline PDF iframe previews)."""
    if authorization and authorization.lower().startswith("bearer "):
        raw_token = authorization[7:].strip()
    elif token and token.strip():
        raw_token = token.strip()
    else:
        raise AppError(
            code="UNAUTHORIZED",
            message="请先登录后再访问",
            status_code=401,
        )
    if not raw_token:
        raise AppError(
            code="UNAUTHORIZED",
            message="请先登录后再访问",
            status_code=401,
        )
    return decode_and_load_user(raw_token, db, settings)


def require_admin(user: User = Depends(require_user)) -> User:
    """Require admin or super_admin role."""
    if user.role not in ("admin", "super_admin"):
        raise AppError(
            code="FORBIDDEN",
            message="需要管理员权限",
            status_code=403,
        )
    return user


def require_admin_write(
    user: User = Depends(require_admin),
    settings: Settings = Depends(get_settings),
) -> User:
    """Enforce ENABLE_ADMIN_WRITE on mutating admin endpoints."""
    if not settings.enable_admin_write:
        raise AppError(
            code="ADMIN_WRITE_DISABLED",
            message="当前环境已禁用管理端写操作（ENABLE_ADMIN_WRITE=false）",
            status_code=403,
        )
    return user


def require_super_admin(user: User = Depends(require_user)) -> User:
    """Require super_admin role."""
    if user.role != "super_admin":
        raise AppError(
            code="FORBIDDEN",
            message="仅主管理员可执行此操作",
            status_code=403,
        )
    return user
