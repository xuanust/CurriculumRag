"""认证、用户档案与主管理员管理接口的 Pydantic v2 模型。

职责：
- 定义 RSA 公钥下发、注册/登录（密码与注册密钥均为 RSA 密文）、个人资料、改密、
  注册密钥轮换及用户状态管理请求/响应体。

输入/输出：
- 输入：认证与用户管理 HTTP JSON 载荷；
- 输出：经字段长度与必填校验的 DTO 对象。

上下游调用关系：
- 上游：`app.api.routes_auth` 与 `app.modules.auth.service`；
- 下游：依赖 Pydantic `BaseModel`。
"""
from __future__ import annotations

from pydantic import BaseModel, Field


class PublicKeyResponse(BaseModel):
    """RSA-2048 传输公钥及 `key_id` 响应模型。"""
    key_id: str
    public_key_pem: str
    algorithm: str


class UserProfile(BaseModel):
    """脱敏后的对外用户档案（不含密码哈希与锁定细节）。"""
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
    """用户注册请求体（密码与可选管理员注册密钥须经公钥加密）。"""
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
    """用户登录请求体（密码须经公钥加密，支持 `remember_me` 延长令牌有效期）。"""
    username: str = Field(..., min_length=1, max_length=64)
    encrypted_password: str = Field(..., min_length=1)
    key_id: str | None = None
    remember_me: bool = False


class AuthResponse(BaseModel):
    """登录/注册/改密成功返回的 Bearer 令牌与用户信息。"""
    access_token: str
    token_type: str = "bearer"
    expires_in: int
    user: UserProfile


class MeResponse(BaseModel):
    """`/api/auth/me` 响应（附带库内可用培养方案专业列表）。"""
    user: UserProfile
    available_majors: list[str]


class UpdateProfileRequest(BaseModel):
    """个人偏好资料修改请求体。"""
    display_name: str | None = Field(default=None, max_length=64)
    default_major: str | None = Field(default=None, max_length=64)
    default_enrollment_ym: str | None = Field(default=None, max_length=16)


class ChangePasswordRequest(BaseModel):
    """修改密码请求体（新旧密码均需 RSA 公钥加密）。"""
    encrypted_old_password: str = Field(..., min_length=1)
    encrypted_new_password: str = Field(..., min_length=1)
    key_id: str | None = None
    remember_me: bool = False


class MasterKeyResponse(BaseModel):
    """主管理员查看/轮换注册密钥的响应体。"""
    register_key: str
    updated_at: str
    updated_by_username: str | None = None


class RotateMasterKeyRequest(BaseModel):
    """轮换管理员注册密钥请求体（留空则由服务端随机生成）。"""
    encrypted_new_key: str | None = None
    key_id: str | None = None


class AdminUserItem(BaseModel):
    """主管理员视角用户列表项（额外包含连续失败次数与锁定截止时间）。"""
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
    """主管理员用户列表响应模型。"""
    total: int
    items: list[AdminUserItem]


class UpdateUserStatusRequest(BaseModel):
    """启用或禁用账号的状态更新请求体。"""
    is_active: bool
