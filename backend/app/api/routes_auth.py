"""用户认证、个人资料与主管理员账号/注册密钥管理接口。

职责：
- `auth_router`（`/api/auth`）：公钥获取、注册、登录、当前用户信息及可选专业列表、资料修改、改密、登出；
- `super_admin_auth_router`（`/api/admin/auth`）：主管理员查看/轮换管理员注册密钥、用户列表筛选、启停与删除账号。

输入/输出：
- 输入：RSA 加密后的密码/密钥字段及个人资料/筛选条件，JWT 鉴权依赖；
- 输出：JWT 登录响应、公钥信息、用户档案与管理列表响应模型。

上下游调用关系：
- 上游：`app.main` 注册路由；前端登录弹窗、个人设置与主管理员控制台调用；
- 下游：委派至 `ServiceRegistry.auth`（`AuthService`）与 `ServiceRegistry.cipher`（`RSATransportCipher`）。
"""
from __future__ import annotations

from fastapi import APIRouter, Depends, Query
from sqlalchemy.orm import Session

from app.api.deps import ServiceRegistry, get_registry
from app.core.auth import require_super_admin, require_user
from app.core.config import get_settings
from app.db.models import Document, User
from app.db.session import get_db
from app.modules.auth.service import _to_profile
from app.schemas.auth import (
    AdminUserItem,
    AdminUserListResponse,
    AuthResponse,
    ChangePasswordRequest,
    LoginRequest,
    MasterKeyResponse,
    MeResponse,
    PublicKeyResponse,
    RegisterRequest,
    RotateMasterKeyRequest,
    UpdateProfileRequest,
    UpdateUserStatusRequest,
    UserProfile,
)

auth_router = APIRouter(prefix="/api/auth", tags=["auth"])
super_admin_auth_router = APIRouter(prefix="/api/admin/auth", tags=["admin-auth"])


@auth_router.get("/public-key", response_model=PublicKeyResponse)
def get_public_key(reg: ServiceRegistry = Depends(get_registry)) -> PublicKeyResponse:
    """下发当前 RSA-2048 传输公钥与 `key_id`，供前端加密密码和注册密钥。"""
    return PublicKeyResponse(**reg.cipher.get_public_key_payload())


@auth_router.post("/register", response_model=AuthResponse)
def register(
    req: RegisterRequest,
    db: Session = Depends(get_db),
    reg: ServiceRegistry = Depends(get_registry),
) -> AuthResponse:
    """注册普通用户或凭管理员注册密钥注册管理员账号，并直接签发 JWT。"""
    return reg.auth.register(db, req)


@auth_router.post("/login", response_model=AuthResponse)
def login(
    req: LoginRequest,
    db: Session = Depends(get_db),
    reg: ServiceRegistry = Depends(get_registry),
) -> AuthResponse:
    """校验加密密码与锁定策略，登录成功后返回 JWT 及用户档案。"""
    return reg.auth.login(db, req)


@auth_router.get("/me", response_model=MeResponse)
def get_me(
    current_user: User = Depends(require_user),
    db: Session = Depends(get_db),
) -> MeResponse:
    """返回当前登录用户档案及库中已有终稿培养方案的可选专业列表。"""
    rows = (
        db.query(Document.major)
        .filter(Document.revision_status == "final")
        .distinct()
        .all()
    )
    majors = sorted({r[0] for r in rows if r[0]})
    if not majors:
        majors = [get_settings().default_major]
    return MeResponse(user=_to_profile(current_user), available_majors=majors)


@auth_router.put("/profile", response_model=UserProfile)
def update_profile(
    req: UpdateProfileRequest,
    current_user: User = Depends(require_user),
    db: Session = Depends(get_db),
    reg: ServiceRegistry = Depends(get_registry),
) -> UserProfile:
    """更新当前用户的显示名、默认专业及默认入学年月。"""
    return reg.auth.update_profile(db, current_user, req)


@auth_router.post("/change-password", response_model=AuthResponse)
def change_password(
    req: ChangePasswordRequest,
    current_user: User = Depends(require_user),
    db: Session = Depends(get_db),
    reg: ServiceRegistry = Depends(get_registry),
) -> AuthResponse:
    """校验旧密码后更新新密码，递增 `token_version` 踢下线旧会话并签发新 JWT。"""
    return reg.auth.change_password(db, current_user, req)


@auth_router.post("/logout")
def logout(
    current_user: User = Depends(require_user),
    db: Session = Depends(get_db),
    reg: ServiceRegistry = Depends(get_registry),
) -> dict[str, bool]:
    """登出当前用户（通过递增 `token_version` 使已签发 JWT 立即失效）。"""
    reg.auth.logout(db, current_user)
    return {"ok": True}


@super_admin_auth_router.get("/register-key", response_model=MasterKeyResponse)
def get_register_key(
    _operator: User = Depends(require_super_admin),
    db: Session = Depends(get_db),
    reg: ServiceRegistry = Depends(get_registry),
) -> MasterKeyResponse:
    """主管理员解密查看当前管理员注册密钥及更新时间。"""
    return reg.auth.get_master_register_key(db)


@super_admin_auth_router.put("/register-key", response_model=MasterKeyResponse)
def rotate_register_key(
    req: RotateMasterKeyRequest,
    operator: User = Depends(require_super_admin),
    db: Session = Depends(get_db),
    reg: ServiceRegistry = Depends(get_registry),
) -> MasterKeyResponse:
    """主管理员轮换管理员注册密钥（可指定加密自定义密钥或由后端随机生成）。"""
    return reg.auth.rotate_master_register_key(db, operator, req)


@super_admin_auth_router.get("/users", response_model=AdminUserListResponse)
def list_users(
    role: str | None = Query(default=None),
    keyword: str | None = Query(default=None),
    _operator: User = Depends(require_super_admin),
    db: Session = Depends(get_db),
    reg: ServiceRegistry = Depends(get_registry),
) -> AdminUserListResponse:
    """主管理员按角色与关键词分页/筛选系统用户列表。"""
    return reg.auth.list_users(db, role=role, keyword=keyword)


@super_admin_auth_router.patch(
    "/users/{user_id}/status", response_model=AdminUserItem
)
def update_user_status(
    user_id: int,
    req: UpdateUserStatusRequest,
    operator: User = Depends(require_super_admin),
    db: Session = Depends(get_db),
    reg: ServiceRegistry = Depends(get_registry),
) -> AdminUserItem:
    """主管理员启用或禁用指定账号（禁用同时吊销其现有令牌）。"""
    return reg.auth.update_user_status(db, operator, user_id, req.is_active)


@super_admin_auth_router.delete("/users/{user_id}")
def delete_user(
    user_id: int,
    operator: User = Depends(require_super_admin),
    db: Session = Depends(get_db),
    reg: ServiceRegistry = Depends(get_registry),
) -> dict[str, bool]:
    """主管理员删除指定账号。"""
    reg.auth.delete_user(db, operator, user_id)
    return {"ok": True}
