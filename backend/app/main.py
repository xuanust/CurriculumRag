"""FastAPI 装配入口。"""
from __future__ import annotations

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from app.api.routes import router
from app.core.config import get_settings
from app.db.models import init_engine


def create_app() -> FastAPI:
    settings = get_settings()
    init_engine(settings.db_path)

    app = FastAPI(title=settings.app_name, version="0.1.0-mvp")
    app.add_middleware(
        CORSMiddleware,
        allow_origins=["*"],
        allow_methods=["*"],
        allow_headers=["*"],
    )
    app.include_router(router)
    return app


app = create_app()
