"""密码学原语工具集：RSA-OAEP 传输加密、scrypt 密码哈希、AES-256-GCM 静态加密及账号校验。

职责：
- 管理持久化 RSA-2048 密钥对，解密前端提交的敏感认证字段（密码、管理员注册密钥）；
- 使用加盐 scrypt 慢哈希存储密码并采用常量时间比较校验，杜绝明文落库；
- 使用 AES-256-GCM 对数据库内的系统密钥（如主管理员注册密钥）进行静态加密存储；
- 校验用户名格式、密码强度并生成易读无歧义的随机注册密钥。

输入/输出：
- 输入：明文/Base64 密文、密钥路径、主密钥字符串；
- 输出：PEM 公钥信息、Base64 密文/哈希串、解密明文或校验结果；异常时抛出 `AppError`。

上下游调用关系：
- 上游：`app.api.deps.ServiceRegistry`、`app.modules.auth.service.AuthService`；
- 下游：依赖 `cryptography` 库与 `app.core.errors.AppError`。
"""
from __future__ import annotations

import base64
import binascii
import hashlib
import hmac
import os
import re
import secrets
from pathlib import Path

from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import padding, rsa
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from app.core.errors import AppError

SCRYPT_N = 16384
SCRYPT_R = 8
SCRYPT_P = 1
SCRYPT_DKLEN = 32

_USERNAME_RE = re.compile(r"^[A-Za-z0-9_\u4e00-\u9fff]{3,32}$")
_HAS_LETTER_RE = re.compile(r"[A-Za-z]")
_HAS_DIGIT_RE = re.compile(r"[0-9]")
# 去除 I/O/0/1 等易混淆字符，便于管理员人工抄录与输入注册密钥
_KEY_ALPHABET = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"


def sha256_hex(value: str) -> str:
    """返回 UTF-8 文本的小写 SHA-256 十六进制摘要。"""
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def encrypt_with_public_key_pem(public_key_pem: str, plaintext: str) -> str:
    """使用 RSA 公钥 PEM（RSA-OAEP-SHA256）加密 UTF-8 明文并返回 Base64 字符串。"""
    pub = serialization.load_pem_public_key(public_key_pem.encode("utf-8"))
    ct = pub.encrypt(
        plaintext.encode("utf-8"),
        padding.OAEP(
            mgf=padding.MGF1(algorithm=hashes.SHA256()),
            algorithm=hashes.SHA256(),
            label=None,
        ),
    )
    return base64.b64encode(ct).decode("ascii")


class RSATransportCipher:
    """管理 RSA-2048 密钥对，用于认证敏感字段的传输层加密解密（RSA-OAEP-SHA256）。"""

    algorithm: str = "RSA-OAEP-SHA256"

    def __init__(self, key_path: Path | None = None) -> None:
        self._key_path = key_path
        self._private_key = self._load_or_create_key(key_path)
        pub_pem_bytes = self._private_key.public_key().public_bytes(
            encoding=serialization.Encoding.PEM,
            format=serialization.PublicFormat.SubjectPublicKeyInfo,
        )
        self._public_key_pem = pub_pem_bytes.decode("ascii")
        self._key_id = hashlib.sha256(pub_pem_bytes).hexdigest()[:12]

    @staticmethod
    def _load_or_create_key(key_path: Path | None) -> rsa.RSAPrivateKey:
        """若密钥文件存在则加载，否则生成新的 RSA-2048 私钥并按需持久化。"""
        if key_path is not None and key_path.is_file():
            loaded = serialization.load_pem_private_key(
                key_path.read_bytes(), password=None
            )
            if isinstance(loaded, rsa.RSAPrivateKey):
                return loaded
        private_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        if key_path is not None:
            key_path.parent.mkdir(parents=True, exist_ok=True)
            pem = private_key.private_bytes(
                encoding=serialization.Encoding.PEM,
                format=serialization.PrivateFormat.PKCS8,
                encryption_algorithm=serialization.NoEncryption(),
            )
            key_path.write_bytes(pem)
        return private_key

    @property
    def public_key_pem(self) -> str:
        return self._public_key_pem

    @property
    def key_id(self) -> str:
        return self._key_id

    def get_public_key_payload(self) -> dict[str, str]:
        return {
            "key_id": self._key_id,
            "public_key_pem": self._public_key_pem,
            "algorithm": self.algorithm,
        }

    def decrypt_b64(self, ciphertext_b64: str, key_id: str | None = None) -> str:
        """校验 `key_id` 后将 Base64 RSA-OAEP-SHA256 密文解密为 UTF-8 明文。"""
        # 公钥轮换/重启后若客户端持旧 key_id 提交，明确提示重新拉取公钥
        if key_id and key_id.strip() != self._key_id:
            raise AppError(
                code="AUTH_KEY_EXPIRED",
                message="加密公钥已更新，请重新获取公钥后提交",
                status_code=400,
            )
        if not ciphertext_b64 or not ciphertext_b64.strip():
            raise AppError(
                code="INVALID_CIPHERTEXT",
                message="加密数据无效或已过期，请刷新页面后重试",
                status_code=400,
            )
        try:
            raw = base64.b64decode(ciphertext_b64.strip(), validate=True)
            pt = self._private_key.decrypt(
                raw,
                padding.OAEP(
                    mgf=padding.MGF1(algorithm=hashes.SHA256()),
                    algorithm=hashes.SHA256(),
                    label=None,
                ),
            )
            return pt.decode("utf-8")
        except (ValueError, binascii.Error, UnicodeDecodeError) as exc:
            raise AppError(
                code="INVALID_CIPHERTEXT",
                message="加密数据无效或已过期，请刷新页面后重试",
                status_code=400,
            ) from exc


def hash_password(password: str) -> str:
    """使用随机盐 + scrypt 慢哈希生成密码摘要字符串（格式：`scrypt$N$r$p$salt$dk`）。"""
    salt = os.urandom(16)
    dk = hashlib.scrypt(
        password.encode("utf-8"),
        salt=salt,
        n=SCRYPT_N,
        r=SCRYPT_R,
        p=SCRYPT_P,
        dklen=SCRYPT_DKLEN,
    )
    salt_b64 = base64.b64encode(salt).decode("ascii")
    dk_b64 = base64.b64encode(dk).decode("ascii")
    return f"scrypt${SCRYPT_N}${SCRYPT_R}${SCRYPT_P}${salt_b64}${dk_b64}"


def verify_password(password: str, stored_hash: str) -> bool:
    """使用常量时间比较（`hmac.compare_digest`）核对明文密码与 scrypt 哈希，抵御时序攻击。"""
    try:
        parts = stored_hash.split("$")
        if len(parts) != 6 or parts[0] != "scrypt":
            return False
        n, r, p = int(parts[1]), int(parts[2]), int(parts[3])
        salt = base64.b64decode(parts[4].encode("ascii"))
        expected = base64.b64decode(parts[5].encode("ascii"))
        actual = hashlib.scrypt(
            password.encode("utf-8"),
            salt=salt,
            n=n,
            r=r,
            p=p,
            dklen=len(expected),
        )
        return hmac.compare_digest(actual, expected)
    except (ValueError, binascii.Error, UnicodeEncodeError):
        return False


def _derive_aes_key(master_secret: str) -> bytes:
    """通过域分隔前缀派生 256 位 AES-GCM 静态加密密钥。"""
    return hashlib.sha256(f"crag-secret-at-rest:{master_secret}".encode("utf-8")).digest()


def encrypt_secret_at_rest(plaintext: str, master_secret: str) -> str:
    """使用 AES-256-GCM 与随机 12 字节 nonce 加密静态敏感文本，输出 Base64(nonce+ct)。"""
    key = _derive_aes_key(master_secret)
    nonce = os.urandom(12)
    ct = AESGCM(key).encrypt(nonce, plaintext.encode("utf-8"), None)
    return base64.b64encode(nonce + ct).decode("ascii")


def decrypt_secret_at_rest(ciphertext_b64: str, master_secret: str) -> str:
    """解密 `encrypt_secret_at_rest` 生成的 Base64 AES-256-GCM 密文。"""
    key = _derive_aes_key(master_secret)
    raw = base64.b64decode(ciphertext_b64.encode("ascii"))
    if len(raw) < 13:
        raise ValueError("Invalid AES-GCM payload length")
    nonce, ct = raw[:12], raw[12:]
    return AESGCM(key).decrypt(nonce, ct, None).decode("utf-8")


def validate_username(username: str) -> str:
    """校验并去除用户名首尾空白（3–32 位字母、数字、下划线或中文）。"""
    cleaned = (username or "").strip()
    if not _USERNAME_RE.match(cleaned):
        raise AppError(
            code="INVALID_USERNAME",
            message="用户名需为 3–32 位字母、数字、下划线或中文",
            status_code=422,
        )
    return cleaned


def validate_password_strength(password: str) -> None:
    """校验密码长度为 8–72 位且同时包含字母与数字。"""
    if (
        len(password) < 8
        or len(password) > 72
        or not _HAS_LETTER_RE.search(password)
        or not _HAS_DIGIT_RE.search(password)
    ):
        raise AppError(
            code="WEAK_PASSWORD",
            message="密码长度需为 8–72 位，且同时包含字母和数字",
            status_code=422,
        )


def generate_master_register_key() -> str:
    """生成不含易混淆字符的随机主管理员注册密钥（`CRAG-XXXX-XXXX-XXXX`）。"""
    segs = ["".join(secrets.choice(_KEY_ALPHABET) for _ in range(4)) for _ in range(3)]
    return f"CRAG-{segs[0]}-{segs[1]}-{segs[2]}"
