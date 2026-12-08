from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any

from fastapi import FastAPI, HTTPException, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles

from app.api import admin as admin_api
from app.api import auth as auth_api
from app.api import chat as chat_api
from app.api import companion as companion_api
from app.channels.qq_ws import qq_channel_service
from app.core.config import PERSONAS_DIR, WEB_DIST_DIR, settings
from app.core.db import SessionLocal
from app.core.logging import configure_logging, get_trace_id, new_trace_id
from app.core.media import UPLOADS_DIR
from app.dialogue.service import dialogue_service
from app.life_loop.surf_engine import life_loop_service
from app.seed import seed_initial_data


@asynccontextmanager
async def lifespan(_app: FastAPI) -> AsyncIterator[None]:
    configure_logging()
    async with SessionLocal() as db:
        await seed_initial_data(db)
    if settings.deepseek_api_key and settings.app_env.lower() != "test":
        await dialogue_service.deepseek_provider.probe(settings.deepseek_model)
    if settings.app_env.lower() != "test" and qq_channel_service.is_configured:
        await qq_channel_service.start()
    if settings.app_env.lower() != "test":
        await life_loop_service.start()
    try:
        yield
    finally:
        await life_loop_service.stop()
        await qq_channel_service.stop()


app = FastAPI(
    title="AI Digital Man Companion Server",
    version="0.1.0",
    lifespan=lifespan,
)


@app.middleware("http")
async def attach_trace_id(request: Request, call_next: Any) -> Any:
    tid = new_trace_id()
    response = await call_next(request)
    response.headers["X-Trace-Id"] = tid
    return response


@app.exception_handler(HTTPException)
async def http_exception_handler(_request: Request, exc: HTTPException) -> JSONResponse:
    detail = exc.detail
    if isinstance(detail, dict) and "code" in detail:
        code = str(detail["code"])
        msg = str(detail.get("message", code))
    else:
        code = f"HTTP_{exc.status_code}"
        msg = str(detail)
    return JSONResponse(
        status_code=exc.status_code,
        content={"error": {"code": code, "message": msg, "trace_id": get_trace_id()}},
    )


@app.exception_handler(RequestValidationError)
async def validation_exception_handler(_request: Request, exc: RequestValidationError) -> JSONResponse:
    return JSONResponse(
        status_code=422,
        content={
            "error": {
                "code": "VALIDATION_ERROR",
                "message": "请求参数格式不正确",
                "details": exc.errors(),
                "trace_id": get_trace_id(),
            }
        },
    )


@app.get("/api/health")
async def health() -> dict[str, Any]:
    return {"status": "ok", "version": "0.1.0", "env": settings.app_env}


app.include_router(auth_api.router)
app.include_router(chat_api.router)
app.include_router(companion_api.router)
app.include_router(admin_api.router)

# Serve Zhixia's generated square avatars
zhixia_avatars_dir = PERSONAS_DIR / "zhixia" / "avatars"
if zhixia_avatars_dir.exists():
    app.mount("/avatars/zhixia", StaticFiles(directory=str(zhixia_avatars_dir)), name="zhixia-avatars")

# Serve user-uploaded & QQ-downloaded images for Vision multimodal chat
UPLOADS_DIR.mkdir(parents=True, exist_ok=True)
app.mount("/uploads", StaticFiles(directory=str(UPLOADS_DIR)), name="chat-uploads")

# Serve built Vue 3 SPA from web/dist when present (excluding /api, /ws, /avatars, /uploads)
if (WEB_DIST_DIR / "assets").exists():
    app.mount("/assets", StaticFiles(directory=str(WEB_DIST_DIR / "assets")), name="web-assets")


@app.get("/{full_path:path}", include_in_schema=False)
async def serve_spa_fallback(full_path: str) -> Any:
    if full_path.startswith(("api/", "ws/", "avatars/", "uploads/")):
        raise HTTPException(status_code=404, detail={"code": "NOT_FOUND", "message": "接口或资源不存在"})

    index_file = WEB_DIST_DIR / "index.html"
    if not index_file.exists():
        return JSONResponse(
            status_code=200,
            content={"message": "Backend running. Build frontend via `npm --prefix web run build`."},
        )

    candidate = (WEB_DIST_DIR / full_path).resolve()
    if full_path and candidate.is_file() and str(candidate).startswith(str(WEB_DIST_DIR.resolve())):
        return FileResponse(candidate)
    return FileResponse(index_file)
