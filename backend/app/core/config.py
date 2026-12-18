"""Application configuration and secret helpers."""
from __future__ import annotations

import hashlib
from datetime import datetime, timedelta, timezone
from functools import lru_cache
from pathlib import Path
from typing import Literal

from pydantic import field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

BACKEND_DIR = Path(__file__).resolve().parents[2]
REPO_ROOT = BACKEND_DIR.parent
TZ_SHANGHAI = timezone(timedelta(hours=8))


def now_iso() -> str:
    """Return ISO 8601 timestamp in +08:00 timezone."""
    return datetime.now(TZ_SHANGHAI).isoformat(timespec="seconds")


def clean_secret(value: str | None) -> str:
    """Strip whitespace and matching surrounding quotes from a secret string."""
    if not value:
        return ""
    s = value.strip()
    if len(s) >= 2 and ((s[0] == s[-1] == '"') or (s[0] == s[-1] == "'")):
        s = s[1:-1].strip()
    return s


def mask_key(key: str | None) -> str:
    """Return masked secret representation such as sk-****1234."""
    s = clean_secret(key)
    if not s:
        return ""
    if len(s) <= 8:
        return "****"
    prefix = s[:3] if s.startswith("sk-") else ""
    return f"{prefix}****{s[-4:]}"


def key_fingerprint(key: str | None) -> tuple[int, str]:
    """Return (length, sha256[:8]) fingerprint without exposing key plaintext."""
    s = clean_secret(key)
    if not s:
        return (0, "")
    return (len(s), hashlib.sha256(s.encode("utf-8")).hexdigest()[:8])


class Settings(BaseSettings):
    """Runtime settings loaded from environment variables and .env files."""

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

    # Security / Admin
    admin_token: str = ""
    enable_admin_write: bool = True
    max_file_mb: int = 80

    # Providers
    deepseek_api_key: str = ""
    deepseek_base_url: str = "https://api.deepseek.com/v1"
    gen_model: str = "deepseek-v4-pro"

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
    rewrite_timeout: float = 2.5
    embed_timeout: float = 15.0
    rerank_timeout: float = 4.0
    max_api_concurrency: int = 4

    # Generation
    gen_temperature: float = 0.1
    gen_top_p: float = 0.9
    gen_max_tokens: int = 800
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
    gate1_min_score: float = 0.35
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
        "admin_token",
        mode="before",
    )
    @classmethod
    def _strip_secrets(cls, v: str | None) -> str:
        return clean_secret(v)

    @property
    def effective_embed_api_key(self) -> str:
        return self.embed_api_key or self.dashscope_api_key

    @property
    def effective_rerank_api_key(self) -> str:
        return self.rerank_api_key or self.dashscope_api_key

    def resolve_path(self, raw: str) -> Path:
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
    """Return cached Settings instance."""
    return Settings()
