"""Authentication, profile, and super-admin user/key management endpoints."""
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
    return PublicKeyResponse(**reg.cipher.get_public_key_payload())


@auth_router.post("/register", response_model=AuthResponse)
def register(
    req: RegisterRequest,
    db: Session = Depends(get_db),
    reg: ServiceRegistry = Depends(get_registry),
) -> AuthResponse:
    return reg.auth.register(db, req)


@auth_router.post("/login", response_model=AuthResponse)
def login(
    req: LoginRequest,
    db: Session = Depends(get_db),
    reg: ServiceRegistry = Depends(get_registry),
) -> AuthResponse:
    return reg.auth.login(db, req)


@auth_router.get("/me", response_model=MeResponse)
def get_me(
    current_user: User = Depends(require_user),
    db: Session = Depends(get_db),
) -> MeResponse:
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
    return reg.auth.update_profile(db, current_user, req)


@auth_router.post("/change-password", response_model=AuthResponse)
def change_password(
    req: ChangePasswordRequest,
    current_user: User = Depends(require_user),
    db: Session = Depends(get_db),
    reg: ServiceRegistry = Depends(get_registry),
) -> AuthResponse:
    return reg.auth.change_password(db, current_user, req)


@auth_router.post("/logout")
def logout(
    current_user: User = Depends(require_user),
    db: Session = Depends(get_db),
    reg: ServiceRegistry = Depends(get_registry),
) -> dict[str, bool]:
    reg.auth.logout(db, current_user)
    return {"ok": True}


@super_admin_auth_router.get("/register-key", response_model=MasterKeyResponse)
def get_register_key(
    _operator: User = Depends(require_super_admin),
    db: Session = Depends(get_db),
    reg: ServiceRegistry = Depends(get_registry),
) -> MasterKeyResponse:
    return reg.auth.get_master_register_key(db)


@super_admin_auth_router.put("/register-key", response_model=MasterKeyResponse)
def rotate_register_key(
    req: RotateMasterKeyRequest,
    operator: User = Depends(require_super_admin),
    db: Session = Depends(get_db),
    reg: ServiceRegistry = Depends(get_registry),
) -> MasterKeyResponse:
    return reg.auth.rotate_master_register_key(db, operator, req)


@super_admin_auth_router.get("/users", response_model=AdminUserListResponse)
def list_users(
    role: str | None = Query(default=None),
    keyword: str | None = Query(default=None),
    _operator: User = Depends(require_super_admin),
    db: Session = Depends(get_db),
    reg: ServiceRegistry = Depends(get_registry),
) -> AdminUserListResponse:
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
    return reg.auth.update_user_status(db, operator, user_id, req.is_active)


@super_admin_auth_router.delete("/users/{user_id}")
def delete_user(
    user_id: int,
    operator: User = Depends(require_super_admin),
    db: Session = Depends(get_db),
    reg: ServiceRegistry = Depends(get_registry),
) -> dict[str, bool]:
    reg.auth.delete_user(db, operator, user_id)
    return {"ok": True}
