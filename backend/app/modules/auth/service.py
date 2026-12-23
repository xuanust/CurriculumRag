"""AuthService: bootstrap, RSA-encrypted auth, lockout, key rotation, and user management."""
from __future__ import annotations

import hmac
import json
import math
import re
from datetime import datetime, timedelta
from typing import Any

from sqlalchemy import or_
from sqlalchemy.orm import Session

from app.core.auth import create_access_token
from app.core.config import Settings, TZ_SHANGHAI, now_iso
from app.core.crypto import (
    RSATransportCipher,
    decrypt_secret_at_rest,
    encrypt_secret_at_rest,
    generate_master_register_key,
    hash_password,
    sha256_hex,
    validate_password_strength,
    validate_username,
    verify_password,
)
from app.core.errors import AppError
from app.db.models import AuditLog, SystemSecret, User
from app.schemas.auth import (
    AdminUserItem,
    AdminUserListResponse,
    AuthResponse,
    ChangePasswordRequest,
    LoginRequest,
    MasterKeyResponse,
    RegisterRequest,
    RotateMasterKeyRequest,
    UpdateProfileRequest,
    UserProfile,
)

MASTER_REGISTER_KEY_NAME = "master_admin_register_key"
_YM_RE = re.compile(r"^\d{4}-(?:0[1-9]|1[0-2])$")


def _clean_optional_str(val: str | None) -> str | None:
    if val is None:
        return None
    cleaned = val.strip()
    return cleaned or None


def _validate_enrollment_ym(ym: str | None) -> str | None:
    cleaned = _clean_optional_str(ym)
    if cleaned is None:
        return None
    if not _YM_RE.match(cleaned):
        raise AppError(
            code="INVALID_ENROLLMENT_YM",
            message="入学年月格式须为 YYYY-MM（例如 2024-09）",
            status_code=422,
        )
    return cleaned


def _to_profile(user: User) -> UserProfile:
    return UserProfile(
        id=user.id,
        username=user.username,
        display_name=user.display_name,
        role=user.role,
        default_major=user.default_major,
        default_enrollment_ym=user.default_enrollment_ym,
        is_active=user.is_active == 1,
        last_login_at=user.last_login_at,
        created_at=user.created_at,
    )


def _to_admin_item(user: User) -> AdminUserItem:
    return AdminUserItem(
        id=user.id,
        username=user.username,
        display_name=user.display_name,
        role=user.role,
        default_major=user.default_major,
        default_enrollment_ym=user.default_enrollment_ym,
        is_active=user.is_active == 1,
        failed_login_attempts=user.failed_login_attempts,
        locked_until=user.locked_until,
        last_login_at=user.last_login_at,
        created_at=user.created_at,
    )


class AuthService:
    """Encapsulates authentication, account lifecycle, and master register key governance."""

    def __init__(self, settings: Settings, cipher: RSATransportCipher) -> None:
        self.settings = settings
        self.cipher = cipher

    @staticmethod
    def _log_audit(db: Session, event_type: str, payload: dict[str, Any]) -> None:
        rec = AuditLog(
            ts=now_iso(),
            event_type=event_type,
            payload_json=json.dumps(payload, ensure_ascii=False),
        )
        db.add(rec)
        db.commit()

    def bootstrap_defaults(self, db: Session) -> None:
        """Idempotently seed initial super_admin user and encrypted master register key."""
        changed = False
        ts = now_iso()

        has_super = db.query(User).filter(User.role == "super_admin").first() is not None
        super_user: User | None = None
        if not has_super:
            existing_same_name = (
                db.query(User)
                .filter(User.username == self.settings.super_admin_username)
                .first()
            )
            if existing_same_name is not None:
                existing_same_name.role = "super_admin"
                existing_same_name.is_active = 1
                existing_same_name.updated_at = ts
                super_user = existing_same_name
            else:
                super_user = User(
                    username=self.settings.super_admin_username,
                    display_name="主管理员",
                    password_hash=hash_password(self.settings.super_admin_password),
                    role="super_admin",
                    is_active=1,
                    token_version=1,
                    failed_login_attempts=0,
                    created_at=ts,
                    updated_at=ts,
                )
                db.add(super_user)
                db.flush()
            changed = True
        else:
            super_user = db.query(User).filter(User.role == "super_admin").first()

        secret = (
            db.query(SystemSecret)
            .filter(SystemSecret.secret_key == MASTER_REGISTER_KEY_NAME)
            .first()
        )
        if secret is None:
            raw_key = self.settings.master_admin_register_key or generate_master_register_key()
            secret = SystemSecret(
                secret_key=MASTER_REGISTER_KEY_NAME,
                encrypted_value=encrypt_secret_at_rest(
                    raw_key, self.settings.effective_jwt_secret
                ),
                value_sha256=sha256_hex(raw_key),
                updated_by=super_user.id if super_user else None,
                updated_at=ts,
            )
            db.add(secret)
            changed = True

        if changed:
            db.commit()

    def ensure_bootstrapped(self, db: Session) -> None:
        has_super = db.query(User.id).filter(User.role == "super_admin").first() is not None
        has_secret = (
            db.query(SystemSecret.id)
            .filter(SystemSecret.secret_key == MASTER_REGISTER_KEY_NAME)
            .first()
            is not None
        )
        if not has_super or not has_secret:
            self.bootstrap_defaults(db)

    def register(self, db: Session, req: RegisterRequest) -> AuthResponse:
        self.ensure_bootstrapped(db)

        username = validate_username(req.username)
        role = (req.role or "user").strip()
        if role == "super_admin":
            raise AppError(
                code="FORBIDDEN",
                message="禁止直接注册主管理员账号",
                status_code=403,
            )
        if role not in ("user", "admin"):
            raise AppError(
                code="INVALID_ROLE",
                message="不支持的注册角色，仅允许 user 或 admin",
                status_code=422,
            )

        if db.query(User.id).filter(User.username == username).first() is not None:
            raise AppError(
                code="USERNAME_EXISTS",
                message="该用户名已被注册，请更换用户名",
                status_code=409,
            )

        plain_password = self.cipher.decrypt_b64(req.encrypted_password, req.key_id)
        validate_password_strength(plain_password)

        if role == "admin":
            if not req.encrypted_admin_key:
                raise AppError(
                    code="INVALID_ADMIN_REGISTER_KEY",
                    message="注册管理员账号必须提供主管理员密钥",
                    status_code=403,
                )
            submitted_key = self.cipher.decrypt_b64(
                req.encrypted_admin_key, req.key_id
            ).strip()
            secret = (
                db.query(SystemSecret)
                .filter(SystemSecret.secret_key == MASTER_REGISTER_KEY_NAME)
                .first()
            )
            if secret is None or not hmac.compare_digest(
                sha256_hex(submitted_key), secret.value_sha256
            ):
                self._log_audit(
                    db,
                    "auth_login_fail",
                    {
                        "action": "register_admin",
                        "username": username,
                        "reason": "invalid_admin_register_key",
                    },
                )
                raise AppError(
                    code="INVALID_ADMIN_REGISTER_KEY",
                    message="主管理员密钥错误，无法注册管理员账号",
                    status_code=403,
                )

        default_major = _clean_optional_str(req.default_major) if role == "user" else None
        default_enrollment_ym = (
            _validate_enrollment_ym(req.default_enrollment_ym) if role == "user" else None
        )
        ts = now_iso()
        user = User(
            username=username,
            display_name=_clean_optional_str(req.display_name),
            password_hash=hash_password(plain_password),
            role=role,
            default_major=default_major,
            default_enrollment_ym=default_enrollment_ym,
            is_active=1,
            token_version=1,
            failed_login_attempts=0,
            last_login_at=ts,
            created_at=ts,
            updated_at=ts,
        )
        db.add(user)
        db.commit()
        db.refresh(user)

        self._log_audit(
            db,
            "auth_register",
            {"user_id": user.id, "username": user.username, "role": user.role},
        )
        token, ttl = create_access_token(
            user, remember_me=req.remember_me, settings=self.settings
        )
        return AuthResponse(
            access_token=token,
            expires_in=ttl,
            user=_to_profile(user),
        )

    def login(self, db: Session, req: LoginRequest) -> AuthResponse:
        self.ensure_bootstrapped(db)

        username = req.username.strip()
        user = db.query(User).filter(User.username == username).first()
        if user is None:
            self._log_audit(
                db,
                "auth_login_fail",
                {"username": username, "reason": "user_not_found"},
            )
            raise AppError(
                code="INVALID_CREDENTIALS",
                message="用户名或密码错误",
                status_code=401,
            )

        if user.is_active != 1:
            self._log_audit(
                db,
                "auth_login_fail",
                {"user_id": user.id, "username": user.username, "reason": "disabled"},
            )
            raise AppError(
                code="ACCOUNT_DISABLED",
                message="该账号已被禁用，请联系主管理员",
                status_code=403,
            )

        now_dt = datetime.now(TZ_SHANGHAI)
        if user.locked_until:
            try:
                lock_dt = datetime.fromisoformat(user.locked_until)
                if lock_dt.tzinfo is None:
                    lock_dt = lock_dt.replace(tzinfo=TZ_SHANGHAI)
                if lock_dt > now_dt:
                    rem_min = max(1, math.ceil((lock_dt - now_dt).total_seconds() / 60))
                    raise AppError(
                        code="ACCOUNT_LOCKED",
                        message=f"连续登录失败次数过多，账号已锁定，请 {rem_min} 分钟后再试",
                        status_code=429,
                        detail={
                            "locked_until": user.locked_until,
                            "remaining_minutes": rem_min,
                        },
                    )
            except ValueError:
                user.locked_until = None

        plain_password = self.cipher.decrypt_b64(req.encrypted_password, req.key_id)
        if not verify_password(plain_password, user.password_hash):
            user.failed_login_attempts += 1
            ts = now_iso()
            user.updated_at = ts
            if user.failed_login_attempts >= self.settings.login_max_attempts:
                lock_dt = now_dt + timedelta(minutes=self.settings.login_lock_minutes)
                user.locked_until = lock_dt.isoformat(timespec="seconds")
                db.commit()
                self._log_audit(
                    db,
                    "auth_login_fail",
                    {
                        "user_id": user.id,
                        "username": user.username,
                        "reason": "wrong_password",
                        "attempts": user.failed_login_attempts,
                        "locked": True,
                        "locked_until": user.locked_until,
                    },
                )
                raise AppError(
                    code="ACCOUNT_LOCKED",
                    message=(
                        f"连续登录失败 {self.settings.login_max_attempts} 次，"
                        f"账号已锁定 {self.settings.login_lock_minutes} 分钟"
                    ),
                    status_code=429,
                    detail={
                        "locked_until": user.locked_until,
                        "remaining_minutes": self.settings.login_lock_minutes,
                    },
                )
            remaining = self.settings.login_max_attempts - user.failed_login_attempts
            db.commit()
            self._log_audit(
                db,
                "auth_login_fail",
                {
                    "user_id": user.id,
                    "username": user.username,
                    "reason": "wrong_password",
                    "attempts": user.failed_login_attempts,
                    "locked": False,
                },
            )
            raise AppError(
                code="INVALID_CREDENTIALS",
                message=f"用户名或密码错误（再错 {remaining} 次将锁定 {self.settings.login_lock_minutes} 分钟）",
                status_code=401,
                detail={"remaining_attempts": remaining},
            )

        ts = now_iso()
        user.failed_login_attempts = 0
        user.locked_until = None
        user.last_login_at = ts
        user.updated_at = ts
        db.commit()

        self._log_audit(
            db,
            "auth_login_success",
            {"user_id": user.id, "username": user.username, "role": user.role},
        )
        token, ttl = create_access_token(
            user, remember_me=req.remember_me, settings=self.settings
        )
        return AuthResponse(
            access_token=token,
            expires_in=ttl,
            user=_to_profile(user),
        )

    def update_profile(
        self, db: Session, user: User, req: UpdateProfileRequest
    ) -> UserProfile:
        fields = req.model_fields_set
        if "display_name" in fields:
            user.display_name = _clean_optional_str(req.display_name)
        if "default_major" in fields:
            user.default_major = _clean_optional_str(req.default_major)
        if "default_enrollment_ym" in fields:
            user.default_enrollment_ym = _validate_enrollment_ym(
                req.default_enrollment_ym
            )
        user.updated_at = now_iso()
        db.commit()
        db.refresh(user)
        return _to_profile(user)

    def change_password(
        self, db: Session, user: User, req: ChangePasswordRequest
    ) -> AuthResponse:
        old_pwd = self.cipher.decrypt_b64(req.encrypted_old_password, req.key_id)
        if not verify_password(old_pwd, user.password_hash):
            raise AppError(
                code="INVALID_OLD_PASSWORD",
                message="当前密码不正确",
                status_code=401,
            )
        new_pwd = self.cipher.decrypt_b64(req.encrypted_new_password, req.key_id)
        validate_password_strength(new_pwd)
        user.password_hash = hash_password(new_pwd)
        user.token_version += 1
        user.failed_login_attempts = 0
        user.locked_until = None
        user.updated_at = now_iso()
        db.commit()
        db.refresh(user)

        self._log_audit(
            db,
            "auth_password_change",
            {"user_id": user.id, "username": user.username},
        )
        token, ttl = create_access_token(
            user, remember_me=req.remember_me, settings=self.settings
        )
        return AuthResponse(
            access_token=token,
            expires_in=ttl,
            user=_to_profile(user),
        )

    def logout(self, db: Session, user: User) -> None:
        user.token_version += 1
        user.updated_at = now_iso()
        db.commit()

    def get_master_register_key(self, db: Session) -> MasterKeyResponse:
        self.ensure_bootstrapped(db)
        secret = (
            db.query(SystemSecret)
            .filter(SystemSecret.secret_key == MASTER_REGISTER_KEY_NAME)
            .first()
        )
        if secret is None:
            raise AppError(
                code="SECRET_NOT_FOUND",
                message="主管理员注册密钥未初始化",
                status_code=404,
            )
        plain_key = decrypt_secret_at_rest(
            secret.encrypted_value, self.settings.effective_jwt_secret
        )
        updater_name: str | None = None
        if secret.updated_by is not None:
            updater = db.query(User.username).filter(User.id == secret.updated_by).first()
            updater_name = updater[0] if updater else None
        return MasterKeyResponse(
            register_key=plain_key,
            updated_at=secret.updated_at,
            updated_by_username=updater_name,
        )

    def rotate_master_register_key(
        self, db: Session, operator: User, req: RotateMasterKeyRequest
    ) -> MasterKeyResponse:
        self.ensure_bootstrapped(db)
        if req.encrypted_new_key:
            new_key = self.cipher.decrypt_b64(
                req.encrypted_new_key, req.key_id
            ).strip()
            if len(new_key) < 6 or len(new_key) > 64:
                raise AppError(
                    code="INVALID_REGISTER_KEY",
                    message="自定义注册密钥长度需为 6–64 位",
                    status_code=422,
                )
            mode = "custom"
        else:
            new_key = generate_master_register_key()
            mode = "random"

        secret = (
            db.query(SystemSecret)
            .filter(SystemSecret.secret_key == MASTER_REGISTER_KEY_NAME)
            .first()
        )
        ts = now_iso()
        encrypted = encrypt_secret_at_rest(new_key, self.settings.effective_jwt_secret)
        digest = sha256_hex(new_key)
        if secret is None:
            secret = SystemSecret(
                secret_key=MASTER_REGISTER_KEY_NAME,
                encrypted_value=encrypted,
                value_sha256=digest,
                updated_by=operator.id,
                updated_at=ts,
            )
            db.add(secret)
        else:
            secret.encrypted_value = encrypted
            secret.value_sha256 = digest
            secret.updated_by = operator.id
            secret.updated_at = ts
        db.commit()

        self._log_audit(
            db,
            "auth_key_rotate",
            {
                "operator_id": operator.id,
                "operator_username": operator.username,
                "mode": mode,
            },
        )
        return MasterKeyResponse(
            register_key=new_key,
            updated_at=ts,
            updated_by_username=operator.username,
        )

    def list_users(
        self,
        db: Session,
        *,
        role: str | None = None,
        keyword: str | None = None,
    ) -> AdminUserListResponse:
        q = db.query(User)
        if role and role.strip():
            q = q.filter(User.role == role.strip())
        if keyword and keyword.strip():
            pattern = f"%{keyword.strip()}%"
            q = q.filter(or_(User.username.like(pattern), User.display_name.like(pattern)))
        rows = q.order_by(User.id.asc()).all()
        return AdminUserListResponse(
            total=len(rows),
            items=[_to_admin_item(u) for u in rows],
        )

    def update_user_status(
        self,
        db: Session,
        operator: User,
        target_id: int,
        is_active: bool,
    ) -> AdminUserItem:
        target = db.query(User).filter(User.id == target_id).first()
        if target is None:
            raise AppError(
                code="USER_NOT_FOUND",
                message="目标用户不存在",
                status_code=404,
            )
        if target.id == operator.id or target.role == "super_admin":
            raise AppError(
                code="FORBIDDEN",
                message="不能禁用自身或主管理员账号",
                status_code=403,
            )

        target.is_active = 1 if is_active else 0
        if not is_active:
            target.token_version += 1
        else:
            target.failed_login_attempts = 0
            target.locked_until = None
        target.updated_at = now_iso()
        db.commit()
        db.refresh(target)

        self._log_audit(
            db,
            "auth_user_manage",
            {
                "action": "enable" if is_active else "disable",
                "operator_id": operator.id,
                "operator_username": operator.username,
                "target_id": target.id,
                "target_username": target.username,
            },
        )
        return _to_admin_item(target)

    def delete_user(self, db: Session, operator: User, target_id: int) -> None:
        target = db.query(User).filter(User.id == target_id).first()
        if target is None:
            raise AppError(
                code="USER_NOT_FOUND",
                message="目标用户不存在",
                status_code=404,
            )
        if target.id == operator.id or target.role == "super_admin":
            raise AppError(
                code="FORBIDDEN",
                message="不能删除自身或主管理员账号",
                status_code=403,
            )
        target_username = target.username
        target_role = target.role
        db.delete(target)
        db.commit()

        self._log_audit(
            db,
            "auth_user_manage",
            {
                "action": "delete",
                "operator_id": operator.id,
                "operator_username": operator.username,
                "target_id": target_id,
                "target_username": target_username,
                "target_role": target_role,
            },
        )
