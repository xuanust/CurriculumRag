"""Pydantic v2 schemas for authentication, user profiles, and super-admin management."""
from __future__ import annotations

from pydantic import BaseModel, Field


class PublicKeyResponse(BaseModel):
    key_id: str
    public_key_pem: str
    algorithm: str


class UserProfile(BaseModel):
    id: int
    username: str
    display_name: str | None = None
    role: str
    default_major: str | None = None
    default_enrollment_ym: str | None = None
    is_active: bool
    last_login_at: str | None = None
    created_at: str


class RegisterRequest(BaseModel):
    username: str = Field(..., min_length=1, max_length=64)
    encrypted_password: str = Field(..., min_length=1)
    key_id: str | None = None
    role: str = "user"
    display_name: str | None = Field(default=None, max_length=64)
    default_major: str | None = Field(default=None, max_length=64)
    default_enrollment_ym: str | None = Field(default=None, max_length=16)
    encrypted_admin_key: str | None = None
    remember_me: bool = False


class LoginRequest(BaseModel):
    username: str = Field(..., min_length=1, max_length=64)
    encrypted_password: str = Field(..., min_length=1)
    key_id: str | None = None
    remember_me: bool = False


class AuthResponse(BaseModel):
    access_token: str
    token_type: str = "bearer"
    expires_in: int
    user: UserProfile


class MeResponse(BaseModel):
    user: UserProfile
    available_majors: list[str]


class UpdateProfileRequest(BaseModel):
    display_name: str | None = Field(default=None, max_length=64)
    default_major: str | None = Field(default=None, max_length=64)
    default_enrollment_ym: str | None = Field(default=None, max_length=16)


class ChangePasswordRequest(BaseModel):
    encrypted_old_password: str = Field(..., min_length=1)
    encrypted_new_password: str = Field(..., min_length=1)
    key_id: str | None = None
    remember_me: bool = False


class MasterKeyResponse(BaseModel):
    register_key: str
    updated_at: str
    updated_by_username: str | None = None


class RotateMasterKeyRequest(BaseModel):
    encrypted_new_key: str | None = None
    key_id: str | None = None


class AdminUserItem(BaseModel):
    id: int
    username: str
    display_name: str | None = None
    role: str
    default_major: str | None = None
    default_enrollment_ym: str | None = None
    is_active: bool
    failed_login_attempts: int
    locked_until: str | None = None
    last_login_at: str | None = None
    created_at: str


class AdminUserListResponse(BaseModel):
    total: int
    items: list[AdminUserItem]


class UpdateUserStatusRequest(BaseModel):
    is_active: bool
