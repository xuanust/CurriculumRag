"""FastAPI 主应用入口：负责生命周期初始化、全局异常处理、路由注册与前端 SPA 静态托管。

职责：
- 启动时初始化 SQLite 引擎并幂等引导默认主管理员账号与注册密钥；
- 统一注册健康检查、认证、对话、文档/管理、学分、评测路由；
- 当 `frontend/dist` 存在时挂载 `/assets` 并提供 SPA 404 回退（保留 `/api/*` JSON 404）。

输入/输出：
- 输入：运行时配置 `Settings`（环境变量 / `.env`）与 HTTP 请求；
- 输出：FastAPI ASGI 应用实例 `app` 及统一 JSON/SSE/文件响应。

上下游调用关系：
- 上游：Uvicorn/ASGI 容器或测试客户端导入 `app` / 调用 `create_app()`；
- 下游：挂载 `app.api.routes_*`，通过 `app.db.session` 与 `app.api.deps.get_registry()` 初始化依赖。
"""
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
    """应用生命周期钩子：启动时建表/迁移并初始化默认主管理员及注册密钥。"""
    get_engine()
    db = get_session_factory()()
    try:
        # 幂等创建默认 super_admin 与加密存储的管理员注册密钥，避免首次启动无可用管理员
        get_registry().auth.bootstrap_defaults(db)
    finally:
        db.close()
    yield


def create_app() -> FastAPI:
    """构建并配置 FastAPI 应用实例，挂载所有业务路由与可选的 SPA 静态资源。"""
    settings = get_settings()
    app = FastAPI(
        title=settings.app_name,
        version=settings.app_version,
        lifespan=lifespan,
    )

    @app.exception_handler(AppError)
    async def app_error_handler(_request: Request, exc: AppError) -> JSONResponse:
        # 统一将业务异常转换为规范化 JSON 错误信封（含 code/message/detail/trace_id）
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

    # 仅在前端已构建产物存在时托管静态资源，兼容纯后端开发模式
    dist_dir = settings.frontend_dist_path
    if dist_dir.exists() and (dist_dir / "index.html").exists():
        assets_dir = dist_dir / "assets"
        if assets_dir.exists():
            app.mount("/assets", StaticFiles(directory=str(assets_dir)), name="assets")

        dist_root = dist_dir.resolve()

        @app.exception_handler(404)
        async def spa_fallback_404(request: Request, exc: StarletteHTTPException) -> Response:
            req_path = request.url.path
            # /api 路径的 404 必须返回结构化 JSON，不能误回退到 index.html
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
                    # is_relative_to 防止通过 ../ 路径穿越读取 dist 目录之外的文件
                    if candidate.is_relative_to(dist_root) and candidate.is_file():
                        return FileResponse(candidate)
                return FileResponse(
                    dist_root / "index.html",
                    headers={"Cache-Control": "no-cache, no-store, must-revalidate"},
                )
            return JSONResponse(status_code=404, content={"detail": str(exc.detail)})

    return app


app = create_app()
