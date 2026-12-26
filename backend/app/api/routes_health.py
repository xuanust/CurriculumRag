"""健康检查接口（§5.3.14）：本地存活探针 `/api/health` 与缓存版外部依赖探针 `/api/health/deps`。

职责：
- `/api/health` 仅检查本地 SQLite 连通性与索引/文档统计，不发起任何外网请求，供 Docker HEALTHCHECK 高频调用；
- `/api/health/deps` 仅限管理员调用，通过 `DepsHealthCache` 以 60s 缓存并发探测 DeepSeek/Embedding/Rerank 可用性。

输入/输出：
- 输入：数据库会话、服务注册表及可选 `force` 强制刷新标记；
- 输出：服务状态、语料哈希、切片数或各外部依赖延迟与可达性字典。

上下游调用关系：
- 上游：`app.main` 挂载于 `/api`，容器探针与管理端系统状态页调用；
- 下游：调用 `ServiceRegistry.index_manager.get_stats` 与 `ServiceRegistry.deps_health.check`。
"""
from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends
from sqlalchemy import text
from sqlalchemy.orm import Session

from app.api.deps import ServiceRegistry, get_registry
from app.core.auth import require_admin
from app.db.models import Document
from app.db.session import get_db

router = APIRouter(prefix="/api", tags=["health"])


@router.get("/health")
def health_local(
    db: Session = Depends(get_db),
    reg: ServiceRegistry = Depends(get_registry),
) -> dict[str, Any]:
    """轻量级本地存活检查（零外部 HTTP 调用），供 Docker HEALTHCHECK 与负载均衡探针使用。"""
    db.execute(text("SELECT 1"))
    stats = reg.index_manager.get_stats(db)
    docs_online = (
        db.query(Document)
        .filter(Document.parse_status.in_(("online", "needs_fix")))
        .count()
    )
    return {
        "status": "ok",
        "db": "ok",
        "vector_matrix": "ok" if stats["chunks_embedded"] > 0 else "pending",
        "bm25": "ok",
        "corpus_hash": stats["corpus_hash"],
        "documents_online": docs_online,
        "chunks": stats["chunks_total"],
        "chunks_embedded": stats["chunks_embedded"],
    }


@router.get("/health/deps", dependencies=[Depends(require_admin)])
async def health_deps(
    force: bool = False,
    reg: ServiceRegistry = Depends(get_registry),
) -> dict[str, Any]:
    """探测外部模型依赖（DeepSeek / Embedding / Rerank）可达性，默认缓存 60 秒。"""
    return await reg.deps_health.check(reg.llm, reg.embed, reg.rerank, force=force)
