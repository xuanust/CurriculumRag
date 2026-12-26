"""应用全局配置中心与密钥清洗/脱敏辅助函数。

职责：
- 通过 Pydantic `BaseSettings` 从环境变量及 `.env`（`backend/.env` 与仓库根 `.env`）加载运行时配置；
- 提供东八区 ISO 时间戳、密钥去引号清洗、脱敏展示、指纹摘要及相对路径解析工具；
- 在未显式配置 `JWT_SECRET_KEY` 时自动生成并持久化至 `data/.jwt_secret`。

输入/输出：
- 输入：系统环境变量、`backend/.env`、仓库根目录 `.env`；
- 输出：缓存的 `Settings` 单例及格式化时间/脱敏密钥字符串。

上下游调用关系：
- 上游：几乎所有后端模块（入口、鉴权、数据库、Provider、检索/生成/校验/学分管线）；
- 下游：依赖 `app.core.logging.get_logger` 输出密钥自动生成告警日志。
"""
from __future__ import annotations

import hashlib
import secrets
from datetime import datetime, timedelta, timezone
from functools import lru_cache
from pathlib import Path
from typing import Literal

from pydantic import field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

from app.core.logging import get_logger

BACKEND_DIR = Path(__file__).resolve().parents[2]
REPO_ROOT = BACKEND_DIR.parent
TZ_SHANGHAI = timezone(timedelta(hours=8))
_logger = get_logger(__name__)


def now_iso() -> str:
    """返回东八区（+08:00）秒级精度 ISO 8601 时间戳字符串。"""
    return datetime.now(TZ_SHANGHAI).isoformat(timespec="seconds")


def clean_secret(value: str | None) -> str:
    """去除密钥字符串首尾空白及成对包裹的单/双引号。"""
    if not value:
        return ""
    s = value.strip()
    if len(s) >= 2 and ((s[0] == s[-1] == '"') or (s[0] == s[-1] == "'")):
        s = s[1:-1].strip()
    return s


def mask_key(key: str | None) -> str:
    """返回脱敏后的密钥表示（如 `sk-****1234`），避免明文泄露。"""
    s = clean_secret(key)
    if not s:
        return ""
    if len(s) <= 8:
        return "****"
    prefix = s[:3] if s.startswith("sk-") else ""
    return f"{prefix}****{s[-4:]}"


def key_fingerprint(key: str | None) -> tuple[int, str]:
    """返回 `(长度, sha256前8位)` 指纹，用于在日志/排查中比对密钥而不暴露明文。"""
    s = clean_secret(key)
    if not s:
        return (0, "")
    return (len(s), hashlib.sha256(s.encode("utf-8")).hexdigest()[:8])


class Settings(BaseSettings):
    """从环境变量及 `.env` 文件加载的运行时配置模型。"""

    model_config = SettingsConfigDict(
        env_file=(str(BACKEND_DIR / ".env"), str(REPO_ROOT / ".env")),
        env_file_encoding="utf-8",
        extra="ignore",
        case_sensitive=False,
    )

    # App & Storage
    app_name: str = "CurriculumRAG"
    app_version: str = "2.0.0"
    debug: bool = False
    db_path: str = "data/curriculum.db"
    data_dir: str = "data"
    parse_rules_dir: str = "parse_rules"
    frontend_dist_dir: str = "../frontend/dist"
    default_major: str = "软件工程"
    transcript_salt: str = "crag-v2-salt"

    # Security / Auth
    jwt_secret_key: str = ""
    jwt_expire_hours: int = 24
    jwt_remember_days: int = 7
    super_admin_username: str = "superadmin"
    super_admin_password: str = "Admin@2024"
    master_admin_register_key: str = "CRAG-MASTER-2024"
    login_max_attempts: int = 5
    login_lock_minutes: int = 15
    enable_admin_write: bool = True
    max_file_mb: int = 80

    # Providers
    deepseek_api_key: str = ""
    deepseek_base_url: str = "https://api.deepseek.com/v1"
    gen_model: str = "deepseek-flash"

    dashscope_api_key: str = ""

    embed_api_key: str = ""
    embed_base_url: str = "https://dashscope.aliyuncs.com/compatible-mode/v1"
    embed_model: str = "text-embedding-v3"
    embed_dim: int = 1024
    embed_batch_size: int = 10

    rerank_provider: Literal["dashscope", "openai_compat"] = "dashscope"
    rerank_api_key: str = ""
    rerank_base_url: str = "https://dashscope.aliyuncs.com/api/v1/services/rerank/text-rerank/text-rerank"
    rerank_model: str = "gte-rerank-v2"

    # Timeouts & concurrency
    llm_timeout_connect: float = 5.0
    llm_timeout_read: float = 60.0
    rewrite_timeout: float = 12.0
    embed_timeout: float = 15.0
    rerank_timeout: float = 8.0
    max_api_concurrency: int = 4

    # Generation
    gen_temperature: float = 0.1
    gen_top_p: float = 0.9
    gen_max_tokens: int = 2048
    gen_disable_thinking: bool = True
    max_context_tokens: int = 6000

    # Chunker
    chunk_max_tokens: int = 320
    chunk_min_tokens: int = 40
    parent_expand_max: int = 3

    # Retriever & Reranker
    top_k_dense: int = 20
    top_k_sparse: int = 20
    rrf_k: int = 60
    fused_top_k: int = 30
    rerank_top_n: int = 6
    min_text_len: int = 12

    # Normalizer
    fuzzy_threshold: float = 0.86
    vector_threshold: float = 0.92
    max_alias_expand: int = 3

    # Verifier & Gatekeeper
    verifier_mode: Literal["rule", "model", "hybrid"] = "hybrid"
    weak_ratio_threshold: float = 0.30
    numeric_tolerance: float = 0.0
    clause_keyword_coverage: float = 0.60
    max_assertions_check: int = 20
    gate1_min_score: float = 0.20
    bm25_min_raw_score: float = 1.5
    gate1_entity_strict: bool = True
    citation_max: int = 3
    citation_min: int = 1

    # Credit
    dedup_policy: Literal["max_score", "passed_first", "latest"] = "max_score"

    @field_validator(
        "deepseek_api_key",
        "dashscope_api_key",
        "embed_api_key",
        "rerank_api_key",
        "jwt_secret_key",
        "super_admin_password",
        "master_admin_register_key",
        mode="before",
    )
    @classmethod
    def _strip_secrets(cls, v: str | None) -> str:
        return clean_secret(v)

    @property
    def effective_jwt_secret(self) -> str:
        """获取有效 JWT 密钥：优先使用配置值，否则读取或自动生成持久化至 `data/.jwt_secret`。"""
        if self.jwt_secret_key:
            return self.jwt_secret_key
        secret_file = self.data_path / ".jwt_secret"
        if secret_file.is_file():
            existing = secret_file.read_text(encoding="utf-8").strip()
            if existing:
                return existing
        # 持久化自动生成的密钥，确保服务重启后既有登录会话不会全部失效
        generated = secrets.token_hex(32)
        secret_file.parent.mkdir(parents=True, exist_ok=True)
        secret_file.write_text(generated, encoding="utf-8")
        _logger.warning(
            "JWT_SECRET_KEY 未在 .env 中配置，已自动生成并持久化至 %s（建议在生产 .env 中显式配置）",
            secret_file,
        )
        return generated

    @property
    def rsa_key_file(self) -> Path:
        return self.data_path / ".auth_rsa_private.pem"

    @property
    def effective_embed_api_key(self) -> str:
        """Embedding API 密钥回退链：优先 `EMBED_API_KEY`，未配置时复用 `DASHSCOPE_API_KEY`。"""
        return self.embed_api_key or self.dashscope_api_key

    @property
    def effective_rerank_api_key(self) -> str:
        """Rerank API 密钥回退链：优先 `RERANK_API_KEY`，未配置时复用 `DASHSCOPE_API_KEY`。"""
        return self.rerank_api_key or self.dashscope_api_key

    def resolve_path(self, raw: str) -> Path:
        """将相对路径相对于 `BACKEND_DIR` 解析为绝对路径，绝对路径原样返回。"""
        p = Path(raw)
        if p.is_absolute():
            return p
        return (BACKEND_DIR / p).resolve()

    @property
    def db_file(self) -> Path:
        return self.resolve_path(self.db_path)

    @property
    def data_path(self) -> Path:
        return self.resolve_path(self.data_dir)

    @property
    def parse_rules_path(self) -> Path:
        return self.resolve_path(self.parse_rules_dir)

    @property
    def frontend_dist_path(self) -> Path:
        return self.resolve_path(self.frontend_dist_dir)


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    """返回进程级缓存的 `Settings` 单例。"""
    return Settings()
