"""Admin authentication and write-gate dependencies."""
from __future__ import annotations

import hmac

from fastapi import Depends, Header

from app.core.config import Settings, get_settings
from app.core.errors import AppError


def require_admin(
    authorization: str | None = Header(default=None),
    settings: Settings = Depends(get_settings),
) -> str:
    """Verify Bearer ADMIN_TOKEN using constant-time comparison."""
    expected = settings.admin_token
    if not expected:
        raise AppError(
            code="ADMIN_TOKEN_UNSET",
            message="管理端令牌未配置，拒绝访问管理接口",
            status_code=401,
        )
    if not authorization or not authorization.lower().startswith("bearer "):
        raise AppError(
            code="UNAUTHORIZED",
            message="缺少或格式错误的 Bearer 认证头",
            status_code=401,
        )
    token = authorization[7:].strip()
    if not hmac.compare_digest(token.encode("utf-8"), expected.encode("utf-8")):
        raise AppError(
            code="UNAUTHORIZED",
            message="管理端令牌无效",
            status_code=401,
        )
    return token


def require_admin_write(
    token: str = Depends(require_admin),
    settings: Settings = Depends(get_settings),
) -> str:
    """Enforce ENABLE_ADMIN_WRITE on mutating admin endpoints."""
    if not settings.enable_admin_write:
        raise AppError(
            code="ADMIN_WRITE_DISABLED",
            message="当前环境已禁用管理端写操作（ENABLE_ADMIN_WRITE=false）",
            status_code=403,
        )
    return token
