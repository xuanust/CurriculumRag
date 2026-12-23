"""Shared singleton service dependencies for FastAPI routes."""
from __future__ import annotations

from app.core.config import get_settings
from app.core.crypto import RSATransportCipher
from app.core.pipeline import ChatPipeline
from app.modules.admin.service import DocumentAdminService
from app.modules.auth.service import AuthService
from app.modules.credit.aggregator import CreditAggregator
from app.modules.eval.service import EvalService
from app.modules.retriever.index import get_index_manager
from app.providers.embed import EmbedProvider
from app.providers.health import DepsHealthCache
from app.providers.llm import LLMProvider
from app.providers.rerank import RerankProvider


class ServiceRegistry:
    """Holds process-wide service singletons (re-creatable in tests)."""

    def __init__(self) -> None:
        self.reset()

    def reset(self) -> None:
        settings = get_settings()
        self.llm = LLMProvider(settings)
        self.embed = EmbedProvider(settings)
        self.rerank = RerankProvider(settings)
        self.index_manager = get_index_manager()
        self.pipeline = ChatPipeline(
            settings=settings,
            llm_provider=self.llm,
            embed_provider=self.embed,
            rerank_provider=self.rerank,
            index_manager=self.index_manager,
        )
        self.admin = DocumentAdminService(
            settings=settings,
            embed_provider=self.embed,
            index_manager=self.index_manager,
        )
        self.credit = CreditAggregator(settings)
        self.eval = EvalService(settings)
        self.deps_health = DepsHealthCache(ttl_seconds=60.0)
        self.cipher = RSATransportCipher(settings.rsa_key_file)
        self.auth = AuthService(settings=settings, cipher=self.cipher)


_REGISTRY = ServiceRegistry()


def get_registry() -> ServiceRegistry:
    return _REGISTRY
