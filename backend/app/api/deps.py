"""FastAPI 路由共享的进程级单例服务注册表。

职责：
- 集中创建并持有 LLM/Embed/Rerank Provider、索引管理器、问答管线、文档管理、学分归集、评测、健康缓存、RSA 密码器与认证服务实例；
- 支持通过 `reset()` 在测试或配置重载时重建全部单例。

输入/输出：
- 输入：全局 `get_settings()` 配置与 `get_index_manager()` 索引管理器；
- 输出：通过 `get_registry()` 返回的 `ServiceRegistry` 单例对象。

上下游调用关系：
- 上游：`app.main` 及 `app.api.routes_*` 通过 `Depends(get_registry)` 获取服务；
- 下游：聚合 `app.core.*`、`app.providers.*`、`app.modules.*` 的核心服务类。
"""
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
    """持有进程级核心服务单例的容器（可在测试中调用 `reset()` 重置）。"""

    def __init__(self) -> None:
        self.reset()

    def reset(self) -> None:
        """按当前配置重新实例化所有 Provider 与业务服务，并共享同一索引管理器。"""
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
    """返回全局服务注册表单例。"""
    return _REGISTRY
