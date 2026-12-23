"""Health endpoints (§5.3.14): /api/health (local only) & /api/health/deps (60s cache)."""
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
    """Lightweight local存活 check for Docker HEALTHCHECK (zero external HTTP calls)."""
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
    """External dependency probe with 60s cache."""
    return await reg.deps_health.check(reg.llm, reg.embed, reg.rerank, force=force)
