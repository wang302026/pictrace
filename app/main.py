"""FastAPI application entry point."""
from __future__ import annotations

import asyncio
import hashlib
import io
import json
import os
import platform
import shutil
import time
import zipfile
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Optional
from urllib.parse import quote, urlparse

from fastapi import FastAPI, File, Form, HTTPException, Query, Request, UploadFile
from fastapi.responses import FileResponse, JSONResponse, PlainTextResponse, Response, StreamingResponse
from fastapi.staticfiles import StaticFiles

from .adapters import list_platforms
from .adapters.http_client import HttpClient
from .config import (
    AppConfig, DEFAULT_SETTINGS, SECRET_KEYS, SECRET_MASK, SECRET_SETTING_KEYS, get_config,
)
from .db import Database
from .ocr import ocr_available
from .keywords import normalize_options, split_keywords, vision_available
from .matcher import TargetImage, load_pil_image
from .media import yt_dlp_available
from .models import SettingsUpdate, TaskCreate
from .queue import TaskQueue
from .reporting import generate_reports
from PIL import Image

from .security import make_http_basic_validator, safe_join, sanitize_component, validate_url

config: AppConfig = get_config()
db: Database = Database(config.db_path)
queue: TaskQueue = TaskQueue(db, config)
basic_validator = make_http_basic_validator(config)

MAX_IMAGE_BYTES = 60 * 1024 * 1024
ASSET_EXTS = {".jpg", ".jpeg", ".png", ".webp", ".gif", ".bmp", ".avif"}


@asynccontextmanager
async def lifespan(app: FastAPI):
    config.ensure_dirs()
    queue.start()
    try:
        yield
    finally:
        queue.stop()


app = FastAPI(title="PictTrace · 溯影", version=config.version, lifespan=lifespan)


@app.middleware("http")
async def basic_auth_middleware(request: Request, call_next):
    if basic_validator is not None:
        path = request.url.path
        if path not in ("/api/health",) and not path.startswith("/static/"):
            if not basic_validator(request.headers.get("authorization")):
                headers = {"WWW-Authenticate": 'Basic realm="PictTrace"'}
                if path.startswith("/api/"):
                    return JSONResponse({"detail": "需要登录认证"}, status_code=401, headers=headers)
                return Response("Authentication required", status_code=401, headers=headers)
    return await call_next(request)


if config.static_dir.exists():
    app.mount("/static", StaticFiles(directory=str(config.static_dir)), name="static")


def _media_url(rel: str) -> str:
    if not rel:
        return ""
    if rel.startswith(("http://", "https://", "/")):
        return rel
    return "/media/" + quote(rel, safe="/")


def _decorate_candidate(c: dict) -> dict:
    preview = ""
    if c.get("download_path"):
        preview = _media_url(c["download_path"])
    elif c.get("screenshot_path") and c.get("kind") == "image":
        preview = _media_url(c["screenshot_path"])
    elif c.get("image_url"):
        preview = c["image_url"]
    c["preview_url"] = preview
    c["screenshot_url"] = _media_url(c.get("screenshot_path") or "")
    c["download_url"] = _media_url(c.get("download_path") or "")
    return c


def _decorate_hit(h: dict) -> dict:
    h["screenshot_url"] = _media_url(h.get("screenshot_path") or "")
    h["local_url"] = _media_url(h.get("local_path") or "")
    h["asset_url"] = h.get("video_url") if h.get("kind") == "video" else (h.get("image_url") or "")
    if h.get("kind") == "video" and h.get("timestamp_sec") is not None:
        sec = int(round(float(h["timestamp_sec"])))
        base = h.get("page_url") or ""
        if base:
            sep = "&" if "?" in base else "?"
            h["timestamp_url"] = f"{base}{sep}t={sec}"
        else:
            h["timestamp_url"] = h.get("video_url") or ""
    return h


def _decorate_task(task: dict) -> dict:
    """Attach browser-reachable URLs derived from server-side paths."""
    try:
        rel = Path(task.get("image_path") or "").resolve().relative_to(config.data_dir.resolve()).as_posix()
        task["target_preview_url"] = _media_url(rel)
    except Exception:
        task["target_preview_url"] = ""
    task_id = task.get("id") or ""
    task["report_urls"] = {
        "md": f"/api/tasks/{task_id}/report?format=md",
        "json": f"/api/tasks/{task_id}/report?format=json",
        "zip": f"/api/tasks/{task_id}/export",
    }
    return task


def _task_detail_response(task_id: str) -> dict:
    detail = db.get_task_detail(task_id)
    if not detail:
        raise HTTPException(status_code=404, detail="任务不存在")
    cand_by_id = {c.get("id"): c for c in detail.get("candidates", [])}
    enriched_hits = []
    for h in detail["hits"]:
        c = cand_by_id.get(h.get("candidate_id"))
        if c:
            h["query"] = c.get("query") or ""
            h["source"] = c.get("source") or ""
            h["published_at"] = c.get("published_at") or h.get("published_at") or ""
            h["raw"] = c.get("raw") or {}
            h["extra"] = (c.get("raw") or {}).get("extra") or {}
            h["subscores"] = c.get("subscores") or {}
            if c.get("screenshot_path") and not h.get("screenshot_path"):
                h["screenshot_path"] = c["screenshot_path"]
        sc = float(h.get("score") or 0)
        h["accuracy_grade"] = "极高" if sc >= 0.95 else ("高" if sc >= 0.90 else ("达标" if sc >= 0.85 else "待验证"))
        enriched_hits.append(_decorate_hit(h))
    detail["hits"] = enriched_hits
    detail["suspects"] = [_decorate_candidate(c) for c in detail["suspects"]]
    detail["candidates"] = [_decorate_candidate(c) for c in detail["candidates"]]
    detail["videos"] = [_decorate_candidate(c) for c in detail["videos"]]
    _decorate_task(detail["task"])
    return detail


def _save_asset_from_bytes(data: bytes, filename: str = "") -> dict:
    if len(data) > MAX_IMAGE_BYTES:
        raise HTTPException(status_code=413, detail="图片超过 60MB 限制")
    try:
        img = load_pil_image(data)
    except Exception as exc:
        raise HTTPException(status_code=400, detail=f"无法解析图片: {type(exc).__name__}") from exc
    if img.width < 16 or img.height < 16:
        raise HTTPException(status_code=400, detail="图片尺寸过小")
    sha = hashlib.sha256(data).hexdigest()
    asset_id = sha[:20]
    ext = Path(filename or "").suffix.lower()
    if ext not in ASSET_EXTS:
        try:
            fmt = (Image.open(io.BytesIO(data)).format or "").upper()
        except Exception:
            fmt = ""
        ext = {"JPEG": ".jpg", "PNG": ".png", "WEBP": ".webp", "GIF": ".gif", "BMP": ".bmp", "AVIF": ".avif"}.get(fmt, ".png")
    dest = config.uploads_dir / f"{asset_id}{ext}"
    if not dest.exists():
        dest.write_bytes(data)
    try:
        target = TargetImage(data)
        meta = target.info()
    except Exception as exc:
        raise HTTPException(status_code=400, detail=f"图片指纹计算失败: {exc}") from exc
    record = {
        "asset_id": asset_id,
        "path": str(dest),
        "rel_path": f"uploads/{dest.name}",
        "preview_url": _media_url(f"uploads/{dest.name}"),
        "filename": filename or dest.name,
        "width": meta.get("width"),
        "height": meta.get("height"),
        "hashes": meta.get("hashes"),
        "sha256": sha,
        "bytes": len(data),
        "created_at": time.time(),
    }
    sidecar = config.uploads_dir / f"{asset_id}.json"
    sidecar.write_text(json.dumps(record, ensure_ascii=False, indent=2), encoding="utf-8")
    return record


def _load_asset(asset_id: str) -> Optional[dict]:
    if not asset_id or any(ch not in "0123456789abcdef" for ch in asset_id.lower()):
        return None
    sidecar = config.uploads_dir / f"{asset_id}.json"
    if not sidecar.exists():
        return None
    try:
        rec = json.loads(sidecar.read_text(encoding="utf-8"))
    except Exception:
        return None
    p = Path(rec.get("path") or "")
    if not p.exists():
        return None
    return rec


@app.get("/", include_in_schema=False)
async def index():
    idx = config.static_dir / "index.html"
    if not idx.exists():
        return PlainTextResponse("PictTrace frontend is missing", status_code=500)
    return FileResponse(idx, headers={"Cache-Control": "no-cache"})


@app.get("/api/health")
async def health():
    ytdlp_ok = yt_dlp_available()
    ffmpeg_path = shutil.which(config.ffmpeg) or config.ffmpeg
    return {
        "ok": True,
        "name": "PictTrace",
        "version": config.version,
        "arch": platform.machine(),
        "python": platform.python_version(),
        "time": time.time(),
        "capabilities": {
            "ffmpeg": bool(shutil.which(config.ffmpeg) or Path(config.ffmpeg).exists()),
            "ffprobe": bool(shutil.which(config.ffprobe) or Path(config.ffprobe).exists()),
            "yt_dlp": ytdlp_ok,
            "vision_enabled": vision_available(db.get_settings(masked=False)),
            "ocr": ocr_available(),
            "storyboard_prefilter": True,
            "auth_enabled": bool(config.auth_user),
        },
        "counts": db.counts(),
        "active_tasks": queue.active_count(),
    }


@app.get("/api/meta")
async def meta():
    settings = db.get_settings(masked=True)
    return {
        "version": config.version,
        "arch": platform.machine(),
        "platform_count": len(list_platforms()),
        "ocr": ocr_available(),
        "defaults": DEFAULT_SETTINGS,
        "settings": settings,
        "video_fps_min": 5.0,
    }


@app.get("/api/platforms")
async def platforms():
    settings = db.get_settings(masked=False)
    items = []
    for m in list_platforms():
        pid = m["id"]
        from .adapters import ADAPTERS
        adapter = ADAPTERS[pid]
        ok, reason = adapter.availability(settings)
        m = dict(m)
        m["available"] = ok
        m["availability_reason"] = reason
        m["configured"] = bool(
            (adapter.cookie_setting and settings.get(adapter.cookie_setting)) or
            (adapter.api_key_setting and settings.get(adapter.api_key_setting))
        )
        items.append(m)
    return {"items": items, "total": len(items)}


@app.post("/api/assets")
async def upload_asset(file: UploadFile = File(...)):
    data = await file.read(MAX_IMAGE_BYTES + 1)
    if len(data) > MAX_IMAGE_BYTES:
        raise HTTPException(status_code=413, detail="图片超过 60MB 限制")
    return _save_asset_from_bytes(data, file.filename or "upload.png")


def _create_task_internal(title: str, image_path: str, asset_id: str, image_url: str, image_meta: dict,
                          raw_options: dict, keywords: list[str], enabled_platforms: Optional[list[str]]) -> dict:
    settings = db.get_settings(masked=False)
    raw = dict(raw_options or {})
    if keywords:
        raw["keywords"] = keywords
    if enabled_platforms is not None:
        raw["enabled_platforms"] = enabled_platforms
    opts = normalize_options(raw, settings)
    task = db.create_task(
        title=(title or "图片溯源任务").strip()[:120],
        image_path=image_path, asset_id=asset_id, image_url=image_url,
        image_meta=image_meta, options=opts, status="queued",
    )
    db.add_log(task["id"], "info", f"任务创建：{len(opts.get('keywords') or [])} 条自定义关键词，阈值 {opts['threshold']}，"
                                  f"平台数 {len(opts.get('enabled_platforms')) if opts.get('enabled_platforms') is not None else '默认推荐'}")
    queue.wake()
    return task


@app.post("/api/tasks")
async def create_task(payload: TaskCreate):
    asset_id = payload.asset_id or ""
    image_url = (payload.image_url or "").strip()
    image_meta: dict = {}
    image_path = ""
    if asset_id:
        rec = _load_asset(asset_id)
        if not rec:
            raise HTTPException(status_code=404, detail="素材不存在，请重新上传")
        image_path = rec["path"]
        image_meta = {k: rec.get(k) for k in ("width", "height", "hashes", "sha256")}
    elif image_url:
        try:
            validate_url(image_url, config.allow_private_urls)
            http = HttpClient(db.get_settings(masked=False), allow_private=config.allow_private_urls)
            try:
                data = http.download_bytes(image_url, max_mb=60, timeout=30, retries=1)
            finally:
                http.close()
        except Exception as exc:
            raise HTTPException(status_code=400, detail=f"下载图片失败: {exc}") from exc
        rec = _save_asset_from_bytes(data, Path(urlparse(image_url).path).name or "remote.jpg")
        asset_id = rec["asset_id"]
        image_path = rec["path"]
        image_meta = {k: rec.get(k) for k in ("width", "height", "hashes", "sha256")}
    else:
        raise HTTPException(status_code=422, detail="请上传图片或提供 image_url")
    title = payload.title or f"溯源 · {Path(image_path).name[:40]}"
    task = _create_task_internal(title, image_path, asset_id, image_url, image_meta,
                                 payload.options, payload.keywords, payload.enabled_platforms)
    _decorate_task(task)
    return {"task_id": task["id"], "task": task, "detail_url": f"/api/tasks/{task['id']}"}


@app.post("/api/tasks/upload")
async def create_task_upload(
    file: UploadFile = File(...),
    title: str = Form(""),
    options: str = Form("{}"),
    keywords: str = Form(""),
):
    data = await file.read(MAX_IMAGE_BYTES + 1)
    if len(data) > MAX_IMAGE_BYTES:
        raise HTTPException(status_code=413, detail="图片超过 60MB 限制")
    rec = _save_asset_from_bytes(data, file.filename or "upload.png")
    try:
        opts = json.loads(options or "{}")
        if not isinstance(opts, dict):
            raise ValueError("options must be object")
    except Exception as exc:
        raise HTTPException(status_code=400, detail=f"options 不是合法 JSON: {exc}") from exc
    kw = split_keywords(keywords)
    image_meta = {k: rec.get(k) for k in ("width", "height", "hashes", "sha256")}
    task = _create_task_internal(
        title or f"溯源 · {(file.filename or 'upload')[:40]}", rec["path"], rec["asset_id"], "",
        image_meta, opts, kw, opts.get("enabled_platforms") if isinstance(opts, dict) else None,
    )
    _decorate_task(task)
    return {"task_id": task["id"], "task": task, "detail_url": f"/api/tasks/{task['id']}"}


@app.get("/api/tasks")
async def list_tasks(status: Optional[str] = None, limit: int = Query(50, ge=1, le=200),
                     offset: int = Query(0, ge=0)):
    data = db.list_tasks(limit=limit, offset=offset, status=status)
    for item in data.get("items") or []:
        _decorate_task(item)
    return data


@app.get("/api/tasks/{task_id}")
async def get_task(task_id: str):
    return _task_detail_response(task_id)


@app.post("/api/tasks/{task_id}/cancel")
async def cancel_task(task_id: str):
    res = queue.cancel(task_id)
    if not res.get("ok"):
        raise HTTPException(status_code=400, detail=res.get("error") or "取消失败")
    return res


@app.post("/api/tasks/{task_id}/retry")
async def retry_task(task_id: str):
    new_task = queue.retry(task_id)
    if not new_task:
        raise HTTPException(status_code=404, detail="任务不存在")
    _decorate_task(new_task)
    return {"task_id": new_task["id"], "task": new_task, "detail_url": f"/api/tasks/{new_task['id']}"}


@app.get("/api/tasks/{task_id}/report")
async def get_report(task_id: str, format: str = Query("md", pattern="^(md|json)$")):
    task = db.get_task(task_id)
    if not task:
        raise HTTPException(status_code=404, detail="任务不存在")
    reports = config.reports_dir
    p = reports / (f"{task_id}.md" if format == "md" else f"{task_id}.json")
    if not p.exists():
        generate_reports(db, task_id, config.data_dir, db.get_settings(masked=False))
    if not p.exists():
        raise HTTPException(status_code=404, detail="报告尚未生成")
    media = "text/markdown; charset=utf-8" if format == "md" else "application/json"
    return FileResponse(p, media_type=media, filename=f"pictrace_{task_id[:8]}.{format}")


@app.get("/api/tasks/{task_id}/export")
async def export_task(task_id: str):
    detail = _task_detail_response(task_id)
    task = detail["task"]
    generate_reports(db, task_id, config.data_dir, db.get_settings(masked=False))
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        for fmt, name in (("md", f"report_{task_id[:8]}.md"), ("json", f"report_{task_id[:8]}.json")):
            p = config.reports_dir / f"{task_id}.{fmt}"
            if p.exists():
                zf.write(p, name)
        included = set()
        paths = []
        for h in detail.get("hits") or []:
            paths.extend([h.get("screenshot_path"), h.get("local_path")])
        for c in detail.get("candidates") or []:
            if c.get("status") in ("suspect", "verified"):
                paths.extend([c.get("screenshot_path"), c.get("download_path")])
        for rel in paths:
            if not rel or rel in included or rel.startswith(("http://", "https://")):
                continue
            included.add(rel)
            try:
                src = safe_join(config.data_dir, rel)
                if src.is_file():
                    zf.write(src, f"evidence/{rel}")
            except Exception:
                continue
    buf.seek(0)
    headers = {"Content-Disposition": f'attachment; filename="pictrace_{task_id[:8]}.zip"'}
    return Response(buf.getvalue(), media_type="application/zip", headers=headers)


@app.get("/api/settings")
async def get_settings():
    values = db.get_settings(masked=True)
    raw = db.get_settings(masked=False)
    secrets_set = {k: bool(raw.get(k)) for k in SECRET_KEYS}
    return {
        "values": values,
        "secrets_set": secrets_set,
        "secret_keys": SECRET_KEYS,
        "mask": SECRET_MASK,
        "defaults": DEFAULT_SETTINGS,
        "vision_available": vision_available(raw),
    }


@app.put("/api/settings")
async def put_settings(payload: SettingsUpdate):
    try:
        for key in payload.clear_secrets or []:
            if key in SECRET_SETTING_KEYS:
                db.clear_setting(key)
        updated = db.update_settings(payload.values or {})
    except Exception as exc:
        raise HTTPException(status_code=400, detail=f"保存设置失败: {exc}") from exc
    raw = db.get_settings(masked=False)
    queue.wake()
    return {
        "values": updated,
        "secrets_set": {k: bool(raw.get(k)) for k in SECRET_KEYS},
        "vision_available": vision_available(raw),
    }


@app.get("/api/search-log")
async def search_log(lines: int = Query(120, ge=1, le=1000)):
    settings = db.get_settings(masked=False)
    name = sanitize_component(str(settings.get("log_file_name") or "溯源日志.md"), "溯源日志.md", 64)
    if not name.lower().endswith(".md"):
        name += ".md"
    p = config.data_dir / name
    if not p.exists():
        return {"exists": False, "content": "", "path": name}
    text = p.read_text(encoding="utf-8", errors="replace")
    tail = "\n".join(text.splitlines()[-lines:])
    return {"exists": True, "content": tail, "path": name}


@app.get("/media/{file_path:path}")
async def media(file_path: str):
    try:
        p = safe_join(config.data_dir, file_path)
    except Exception:
        raise HTTPException(status_code=400, detail="非法路径")
    if not p.is_file():
        raise HTTPException(status_code=404, detail="文件不存在")
    media_type = None
    suffix = p.suffix.lower()
    if suffix in (".md", ".json", ".txt"):
        # don't expose arbitrary report/json through media
        raise HTTPException(status_code=404, detail="文件不存在")
    return FileResponse(p, media_type=media_type, headers={"Cache-Control": "public, max-age=3600"})


@app.get("/favicon.ico", include_in_schema=False)
async def favicon():
    return Response(status_code=204)


def main():
    import uvicorn
    host = os.getenv("PICTRACE_HOST", "0.0.0.0")
    port = int(os.getenv("PICTRACE_PORT", "8000"))
    uvicorn.run("app.main:app", host=host, port=port, log_level=os.getenv("PICTRACE_LOG_LEVEL", "info"))


if __name__ == "__main__":
    main()