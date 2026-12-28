from __future__ import annotations

import asyncio
import hmac
import logging
import os
import threading
import urllib.parse
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any, Literal

from fastapi import Body, Depends, FastAPI, HTTPException, Query, Request
from fastapi.responses import HTMLResponse, JSONResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from . import __version__, audio, config, store
from .exports import export_content
from .runtime import Runtime, RuntimeBadRequest, RuntimeConflict, RuntimeNotFound


log = logging.getLogger("study.main")


class StartLoopbackBody(BaseModel):
    title: str = Field(default="", max_length=160)
    language: str = Field(default="zh", max_length=8)
    hint: str = Field(default="", max_length=800)
    device_index: int | None = None


class DemoBody(BaseModel):
    title: str = Field(default="", max_length=160)
    language: str = Field(default="zh", max_length=8)
    hint: str = Field(default="", max_length=800)


runtime = Runtime()


@asynccontextmanager
async def lifespan(_app: FastAPI):
    runtime.startup()
    try:
        yield
    finally:
        runtime.shutdown()


app = FastAPI(
    title="随堂记",
    version=__version__,
    docs_url=None,
    redoc_url=None,
    openapi_url=None,
    lifespan=lifespan,
)


def require_token(request: Request) -> None:
    supplied = request.headers.get("x-app-token") or ""
    if not hmac.compare_digest(supplied, runtime.token):
        raise HTTPException(status_code=403, detail="本地访问令牌无效，请刷新页面。")


@app.exception_handler(RuntimeConflict)
async def _conflict_handler(_request: Request, exc: RuntimeConflict):
    return JSONResponse(status_code=409, content={"detail": str(exc)})


@app.exception_handler(RuntimeBadRequest)
async def _bad_request_handler(_request: Request, exc: RuntimeBadRequest):
    return JSONResponse(status_code=400, content={"detail": str(exc)})


@app.exception_handler(RuntimeNotFound)
async def _not_found_handler(_request: Request, exc: RuntimeNotFound):
    return JSONResponse(status_code=404, content={"detail": str(exc)})


@app.middleware("http")
async def security_headers(request: Request, call_next):
    response = await call_next(request)
    response.headers.setdefault("X-Content-Type-Options", "nosniff")
    response.headers.setdefault("Referrer-Policy", "no-referrer")
    response.headers.setdefault("X-Frame-Options", "DENY")
    if request.url.path.startswith("/api/"):
        response.headers["Cache-Control"] = "no-store"
    return response


@app.get("/", response_class=HTMLResponse)
def index() -> HTMLResponse:
    try:
        template = config.INDEX_TEMPLATE.read_text(encoding="utf-8")
    except FileNotFoundError:
        return HTMLResponse(
            "<h1>随堂记</h1><p>界面文件缺失：static/index.html。</p>", status_code=503
        )
    page = template.replace("__APP_TOKEN__", runtime.token)
    return HTMLResponse(
        page,
        headers={
            "Cache-Control": "no-store",
            "X-Content-Type-Options": "nosniff",
            "Referrer-Policy": "no-referrer",
        },
    )


if config.STATIC_DIR.exists():
    app.mount("/static", StaticFiles(directory=str(config.STATIC_DIR)), name="static")


@app.get("/api/meta", dependencies=[Depends(require_token)])
def api_meta(refresh_audio: bool = False) -> dict[str, Any]:
    if refresh_audio:
        runtime.refresh_audio(force=True)
    return runtime.meta()


@app.get("/api/sessions", dependencies=[Depends(require_token)])
def api_sessions() -> dict[str, Any]:
    return {"sessions": runtime.history()}


@app.post("/api/sessions", dependencies=[Depends(require_token)])
def api_start_loopback(body: StartLoopbackBody) -> dict[str, Any]:
    return runtime.start_loopback(
        {
            "title": body.title,
            "language": body.language,
            "hint": body.hint,
            "device_index": body.device_index,
        }
    )


MAX_UPLOAD_BYTES = int(os.environ.get("STUDY_MAX_UPLOAD_MB", "4096")) * 1024 * 1024


@app.post("/api/sessions/file", dependencies=[Depends(require_token)])
async def api_start_file(
    request: Request,
    name: str = Query(..., max_length=300),
    title: str = Query(default="", max_length=160),
    language: str = Query(default="zh", max_length=8),
    hint: str = Query(default="", max_length=800),
    speed: float = Query(default=config.FILE_SPEED_DEFAULT, ge=0.25, le=8.0),
) -> dict[str, Any]:
    # Streaming the raw request body avoids multipart temp files (large videos
    # can be GBs) and keeps the upload strictly on the local machine.
    runtime._ensure_no_active()
    length = request.headers.get("content-length")
    if length:
        try:
            if int(length) > MAX_UPLOAD_BYTES:
                raise HTTPException(status_code=413, detail="文件超过本地原型的大小限制。")
        except ValueError:
            pass

    dest, safe_name = store.make_upload_path(name)
    written = 0
    try:
        with dest.open("wb") as out:
            async for chunk in request.stream():
                if not chunk:
                    continue
                written += len(chunk)
                if written > MAX_UPLOAD_BYTES:
                    raise HTTPException(status_code=413, detail="文件超过本地原型的大小限制。")
                out.write(chunk)
        if written == 0:
            raise HTTPException(status_code=400, detail="上传的文件是空的。")
        ok, err = await asyncio.to_thread(audio.file_has_audio, str(dest))
        if not ok:
            raise HTTPException(status_code=400, detail=err or "无法读取这个文件的音轨。")
        return await asyncio.to_thread(
            runtime.start_file,
            file_path=dest,
            original_name=safe_name,
            title=title,
            language=language,
            hint=hint,
            speed=speed,
            delete_upload=True,
        )
    except HTTPException:
        try:
            dest.unlink(missing_ok=True)
        except Exception:
            pass
        raise
    except Exception:
        try:
            dest.unlink(missing_ok=True)
        except Exception:
            pass
        raise


@app.post("/api/demo", dependencies=[Depends(require_token)])
def api_demo(body: DemoBody | None = Body(default=None)) -> dict[str, Any]:
    payload = body.model_dump() if body else {}
    return runtime.start_demo(payload)


@app.get("/api/sessions/{session_id}", dependencies=[Depends(require_token)])
def api_session(session_id: str) -> dict[str, Any]:
    return runtime.get_session(session_id)


@app.post("/api/sessions/{session_id}/stop", dependencies=[Depends(require_token)])
def api_stop(session_id: str) -> dict[str, Any]:
    return runtime.request_stop(session_id)


@app.get("/api/sessions/{session_id}/export", dependencies=[Depends(require_token)])
def api_export(
    session_id: str,
    fmt: str = Query(default="md", alias="format"),
    inline: bool = False,
) -> Response:
    snap = runtime.get_session(session_id)
    if snap.get("status") in config.SESSION_ACTIVE_STATUSES:
        raise HTTPException(status_code=409, detail="请先结束并定稿，再导出学习文档。")
    if fmt not in ("md", "html"):
        raise HTTPException(status_code=400, detail="只支持 md 或 html 格式。")
    content, media_type, ext = export_content(snap, fmt)
    safe_title = store.safe_filename(str(snap.get("title") or "study-notes"), "study-notes")
    filename = f"{safe_title}_随堂记.{ext}"
    disposition = "inline" if inline else "attachment"
    quoted = urllib.parse.quote(filename)
    return Response(
        content=content,
        media_type=media_type,
        headers={
            "Content-Disposition": f"{disposition}; filename=\"study-notes.{ext}\"; filename*=UTF-8''{quoted}",
            "Cache-Control": "no-store",
        },
    )

