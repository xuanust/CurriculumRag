"""JWT 令牌签发、验签与基于角色的 FastAPI 鉴权依赖。

职责：
- 签发绑定 `user.token_version` 的 HS256 JWT，支持记住登录延长有效期；
- 校验令牌签名、过期时间、账号启用状态及 `token_version`（支持改密/登出/禁用即时踢下线）；
- 提供普通用户、查询参数令牌、管理员、管理员写开关与主管理员依赖。

输入/输出：
- 输入：ORM `User` 对象或 HTTP `Authorization: Bearer ...` / `?token=` 参数；
- 输出：`(token, ttl_seconds)` 元组或通过校验的 `User` ORM 实例；失败抛出 `AppError`（401/403）。

上下游调用关系：
- 上游：`app.api.routes_*` 路由鉴权与 `AuthService` 签发令牌；
- 下游：依赖 `app.core.config.Settings`、`app.db.models.User`、`app.db.session.get_db`。
"""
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
    """签发绑定 `user.token_version` 的 HS256 JWT，返回 `(token, ttl_seconds)`。"""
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
    """校验 JWT 签名/过期时间，并核对数据库中用户存在性、启用状态与 `token_version`。"""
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
    # 通过比对 token_version（tv）实现无状态 JWT 的即时吊销（改密、登出、禁用账号时递增）
    if payload.get("tv") != user.token_version:
        raise AppError(
            code="TOKEN_REVOKED",
            message="登录状态已失效，请重新登录",
            status_code=401,
        )
    return user


def _extract_bearer(authorization: str | None) -> str:
    """从 Authorization 请求头提取 Bearer 令牌，缺失或格式非法时抛出 401。"""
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
    """要求任意已登录且处于启用状态的账号（user / admin / super_admin）。"""
    token = _extract_bearer(authorization)
    return decode_and_load_user(token, db, settings)


def require_user_or_query_token(
    authorization: str | None = Header(default=None),
    token: str | None = Query(default=None),
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_settings),
) -> User:
    """兼容 Bearer 请求头与 `?token=` 查询参数（供 iframe 内联预览 PDF 使用）。"""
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
    """要求 admin 或 super_admin 角色权限。"""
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
    """在管理端写接口上校验 `ENABLE_ADMIN_WRITE` 环境开关。"""
    if not settings.enable_admin_write:
        raise AppError(
            code="ADMIN_WRITE_DISABLED",
            message="当前环境已禁用管理端写操作（ENABLE_ADMIN_WRITE=false）",
            status_code=403,
        )
    return user


def require_super_admin(user: User = Depends(require_user)) -> User:
    """仅允许 super_admin 主管理员角色访问。"""
    if user.role != "super_admin":
        raise AppError(
            code="FORBIDDEN",
            message="仅主管理员可执行此操作",
            status_code=403,
        )
    return user
