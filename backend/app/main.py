"""FastAPI main application entrypoint."""
from __future__ import annotations

from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse, Response
from fastapi.staticfiles import StaticFiles
from starlette.exceptions import HTTPException as StarletteHTTPException

from app.api.deps import get_registry
from app.api.routes_admin import admin_router, public_docs_router
from app.api.routes_auth import auth_router, super_admin_auth_router
from app.api.routes_chat import router as chat_router
from app.api.routes_credit import router as credit_router
from app.api.routes_eval import router as eval_router
from app.api.routes_health import router as health_router
from app.core.config import get_settings
from app.core.errors import AppError
from app.db.session import get_engine, get_session_factory


@asynccontextmanager
async def lifespan(_app: FastAPI):
    get_engine()
    db = get_session_factory()()
    try:
        get_registry().auth.bootstrap_defaults(db)
    finally:
        db.close()
    yield


def create_app() -> FastAPI:
    settings = get_settings()
    app = FastAPI(
        title=settings.app_name,
        version=settings.app_version,
        lifespan=lifespan,
    )

    @app.exception_handler(AppError)
    async def app_error_handler(_request: Request, exc: AppError) -> JSONResponse:
        return JSONResponse(status_code=exc.status_code, content=exc.to_payload())

    @app.exception_handler(RequestValidationError)
    async def validation_error_handler(_request: Request, exc: RequestValidationError) -> JSONResponse:
        # FastAPI's default payload can echo uploaded grades or authentication fields.
        issues = [{"loc": e["loc"], "type": e["type"]} for e in exc.errors()]
        field = ".".join(str(p) for p in issues[0]["loc"][1:]) if issues else ""
        message = f"请检查参数 {field} 的格式或取值" if field else "请求参数格式错误"
        error = AppError("INVALID_REQUEST", message, 422, detail={"issues": issues})
        return JSONResponse(status_code=422, content=error.to_payload())

    app.include_router(health_router)
    app.include_router(auth_router)
    app.include_router(super_admin_auth_router)
    app.include_router(chat_router)
    app.include_router(public_docs_router)
    app.include_router(admin_router)
    app.include_router(credit_router)
    app.include_router(eval_router)

    dist_dir = settings.frontend_dist_path
    if dist_dir.exists() and (dist_dir / "index.html").exists():
        assets_dir = dist_dir / "assets"
        if assets_dir.exists():
            app.mount("/assets", StaticFiles(directory=str(assets_dir)), name="assets")

        dist_root = dist_dir.resolve()

        @app.exception_handler(404)
        async def spa_fallback_404(request: Request, exc: StarletteHTTPException) -> Response:
            req_path = request.url.path
            if req_path == "/api" or req_path.startswith("/api/"):
                return JSONResponse(
                    status_code=404,
                    content={
                        "error": {
                            "code": "ENDPOINT_NOT_FOUND",
                            "message": f"接口 {req_path} 不存在",
                        }
                    },
                )
            if request.method in ("GET", "HEAD"):
                rel = req_path.lstrip("/")
                if rel:
                    candidate = (dist_root / rel).resolve()
                    if candidate.is_relative_to(dist_root) and candidate.is_file():
                        return FileResponse(candidate)
                return FileResponse(
                    dist_root / "index.html",
                    headers={"Cache-Control": "no-cache, no-store, must-revalidate"},
                )
            return JSONResponse(status_code=404, content={"detail": str(exc.detail)})

    return app


app = create_app()
