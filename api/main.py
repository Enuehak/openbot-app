import os
import time
from contextlib import asynccontextmanager
from typing import Literal

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict

import diagnostics
import jake
import self_heal
from campaigns import router as campaigns_router
from diagnostics import router as diagnostics_router
from free_router import router
from jake import router as jake_router
from server_info import router as server_router
from video import router as video_router
from video_queue import router as video_gpu_router

@asynccontextmanager
async def lifespan(_app: FastAPI):
    """앱이 떠 있는 동안 상시 자가복원 워치독을 함께 돌린다."""
    self_heal.start()
    yield


app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None, lifespan=lifespan)
app.include_router(router)
app.include_router(jake_router)
app.include_router(server_router)
app.include_router(video_gpu_router)
app.include_router(video_router)
app.include_router(campaigns_router)
app.include_router(diagnostics_router)
app.include_router(self_heal.router)


class Selection(BaseModel):
    model_config = ConfigDict(extra="forbid")
    provider: Literal["openai", "openrouter", "deepseek", "gemini", "anthropic"]


@app.middleware("http")
async def record_failures(request: Request, call_next):
    """Keep a short ring of server-side failures so the diagnostics panel can show real errors."""
    started = time.time()
    try:
        response = await call_next(request)
    except Exception as exc:  # noqa: BLE001
        diagnostics.ERRORS.append({"at": round(time.time(), 1), "path": request.url.path,
                                   "status": 500, "type": type(exc).__name__,
                                   "ms": int((time.time() - started) * 1000)})
        del diagnostics.ERRORS[:-diagnostics.ERRORS_MAX]
        raise
    if response.status_code >= 500:
        diagnostics.ERRORS.append({"at": round(time.time(), 1), "path": request.url.path,
                                   "status": response.status_code, "type": "http",
                                   "ms": int((time.time() - started) * 1000)})
        del diagnostics.ERRORS[:-diagnostics.ERRORS_MAX]
    return response


@app.exception_handler(RequestValidationError)
async def invalid(request, exc):
    path = request.url.path
    detail = "invalid_messages" if path.startswith("/api/free/") else "invalid_request" if path.startswith("/api/video") or path.startswith("/api/campaigns") else "지원하는 공식 API를 선택하세요."
    return JSONResponse({"detail": detail}, 422)


@app.post("/api/providers/auto-connect")
def adapter(selection: Selection):
    return {"provider": selection.provider, "protocol": {"gemini": "generateContent", "anthropic": "messages"}.get(selection.provider, "chat/completions"), "key_transport": "browser-to-provider"}


@app.get("/api/health")
def health():
    return {"connector": "available", "workspace_engine": False, "diagnostics": True,
            "self_heal": True, "version": os.getenv("APP_VERSION", "openbot-3")}
