"""Keyword expansion, task option normalisation and optional Vision-model auto tagging."""
from __future__ import annotations

import base64
import json
import re
from pathlib import Path
from typing import Any

import httpx

from .config import DEFAULT_SETTINGS, SECRET_SETTING_KEYS, SECRET_KEYS


SCAN_DEFAULT_KEYS = [
    "threshold", "suspect_margin", "video_enabled", "video_fps", "video_max_seconds",
    "video_windows", "video_window_span", "video_max_candidates_per_platform", "video_max_total", "max_pages",
    "max_results_per_platform", "max_queries_per_platform", "platform_concurrency",
    "download_concurrency", "task_concurrency", "adapter_timeout", "video_max_frames",
    "min_store_score", "request_timeout", "request_delay", "download_timeout",
    "max_download_mb", "max_video_mb", "booru_tags", "dork_sites", "max_note_expansions",
    "expand_notes", "dork_queries_per_site", "dork_results_per_query",
]

BOOL_KEYS = {"video_enabled", "expand_notes"}
INT_KEYS = {
    "video_max_seconds", "video_windows", "video_max_candidates_per_platform", "video_max_total", "max_pages",
    "max_results_per_platform", "max_queries_per_platform", "platform_concurrency",
    "download_concurrency", "task_concurrency", "adapter_timeout", "video_max_frames",
    "max_download_mb", "max_video_mb", "max_note_expansions", "dork_queries_per_site",
    "dork_results_per_query",
}
FLOAT_KEYS = {
    "threshold", "suspect_margin", "video_fps", "video_window_span", "min_store_score", "request_timeout",
    "request_delay", "download_timeout",
}


def split_keywords(raw: Any) -> list[str]:
    if raw is None:
        return []
    if isinstance(raw, str):
        parts = re.split(r"[\n\r]+", raw)
    elif isinstance(raw, (list, tuple, set)):
        parts = []
        for item in raw:
            if item is not None:
                parts.extend(re.split(r"[\n\r]+", str(item)))
    else:
        parts = [str(raw)]
    out, seen = [], set()
    for p in parts:
        p = re.sub(r"\s+", " ", p).strip()
        if p and p not in seen:
            seen.add(p)
            out.append(p)
    return out


def split_tags(raw: Any) -> list[str]:
    if raw is None:
        return []
    if isinstance(raw, (list, tuple, set)):
        items = [str(x).strip() for x in raw]
    else:
        text = str(raw)
        items = []
        for line in re.split(r"[\n\r]+", text):
            line = line.strip()
            if not line:
                continue
            # keep a tag phrase (space = AND tags) intact per line
            items.append(line)
    out, seen = [], set()
    for t in items:
        t = re.sub(r"\s+", " ", t).strip()
        if t and t not in seen:
            seen.add(t)
            out.append(t)
    return out


def _as_bool(value: Any, default: bool) -> bool:
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return bool(value)
    if isinstance(value, str):
        if value.strip().lower() in {"1", "true", "yes", "on"}:
            return True
        if value.strip().lower() in {"0", "false", "no", "off", ""}:
            return False
    return default


def normalize_options(raw: dict | None, settings: dict) -> dict:
    raw = dict(raw or {})
    opts: dict[str, Any] = {}
    for key in SCAN_DEFAULT_KEYS:
        val = raw.get(key, settings.get(key, DEFAULT_SETTINGS.get(key)))
        if val is None:
            val = DEFAULT_SETTINGS.get(key)
        if key in BOOL_KEYS:
            val = _as_bool(val, bool(DEFAULT_SETTINGS.get(key, False)))
        elif key in INT_KEYS:
            try:
                val = int(float(val))
            except (TypeError, ValueError):
                val = int(DEFAULT_SETTINGS.get(key, 0))
        elif key in FLOAT_KEYS:
            try:
                val = float(val)
            except (TypeError, ValueError):
                val = float(DEFAULT_SETTINGS.get(key, 0.0))
        opts[key] = val

    # Clamp safety ranges
    opts["threshold"] = round(min(0.995, max(0.5, opts["threshold"])), 4)
    opts["suspect_margin"] = round(min(0.3, max(0.0, opts["suspect_margin"])), 4)
    opts["video_fps"] = round(min(30.0, max(5.0, opts["video_fps"])), 2)  # 强制 >= 5 fps
    opts["video_max_seconds"] = max(10, min(21600, opts["video_max_seconds"]))
    opts["video_windows"] = max(1, min(12, opts["video_windows"]))
    opts["video_window_span"] = round(min(60.0, max(5.0, opts["video_window_span"])), 1)
    opts["video_max_candidates_per_platform"] = max(0, min(100, opts["video_max_candidates_per_platform"]))
    opts["video_max_total"] = max(0, min(200, opts["video_max_total"]))
    opts["max_pages"] = max(1, min(10, opts["max_pages"]))
    opts["max_results_per_platform"] = max(1, min(500, opts["max_results_per_platform"]))
    opts["max_queries_per_platform"] = max(1, min(30, opts["max_queries_per_platform"]))
    opts["platform_concurrency"] = max(1, min(16, opts["platform_concurrency"]))
    opts["download_concurrency"] = max(1, min(32, opts["download_concurrency"]))
    opts["task_concurrency"] = max(1, min(4, opts["task_concurrency"]))
    opts["adapter_timeout"] = max(15, min(1200, opts["adapter_timeout"]))
    opts["video_max_frames"] = max(50, min(50000, opts["video_max_frames"]))
    opts["min_store_score"] = round(min(0.9, max(0.0, opts["min_store_score"])), 3)
    opts["request_timeout"] = max(5.0, min(120.0, opts["request_timeout"]))
    opts["request_delay"] = max(0.0, min(5.0, opts["request_delay"]))
    opts["download_timeout"] = max(5.0, min(120.0, opts["download_timeout"]))
    opts["max_download_mb"] = max(1, min(300, opts["max_download_mb"]))
    opts["max_video_mb"] = max(10, min(2000, opts["max_video_mb"]))
    opts["max_note_expansions"] = max(0, min(60, opts["max_note_expansions"]))
    opts["dork_queries_per_site"] = max(1, min(5, opts["dork_queries_per_site"]))
    opts["dork_results_per_query"] = max(3, min(50, opts["dork_results_per_query"]))

    # Keywords / tags / sites / platform selection
    opts["keywords"] = split_keywords(raw.get("keywords"))
    opts["use_default_keywords"] = _as_bool(raw.get("use_default_keywords"), True)
    desc = raw.get("description")
    opts["description"] = re.sub(r"\s+", " ", str(desc)).strip()[:300] if desc else ""
    tags = raw.get("tags")
    if isinstance(tags, str):
        opts["tags"] = [t.strip() for t in re.split(r"[,，;；\n]+", tags) if t.strip()]
    elif isinstance(tags, (list, tuple)):
        opts["tags"] = [str(t).strip() for t in tags if str(t).strip()]
    else:
        opts["tags"] = []
    opts["booru_tags"] = split_tags(opts["booru_tags"])
    if not opts["booru_tags"]:
        opts["booru_tags"] = split_tags(settings.get("booru_tags", []))
    dork_sites = raw.get("dork_sites", settings.get("dork_sites", ""))
    if isinstance(dork_sites, (list, tuple)):
        opts["dork_sites"] = "\n".join(str(x).strip() for x in dork_sites if str(x).strip())
    else:
        opts["dork_sites"] = str(dork_sites or "")
    if "enabled_platforms" in raw and raw["enabled_platforms"] is not None:
        ids = raw["enabled_platforms"]
        if isinstance(ids, str):
            ids = [x.strip() for x in ids.split(",") if x.strip()]
        opts["enabled_platforms"] = [str(x) for x in ids]
    else:
        opts["enabled_platforms"] = None
    return opts


def build_queries(options: dict, settings: dict) -> list[str]:
    queries: list[str] = []
    queries.extend(options.get("keywords") or [])
    desc = (options.get("description") or "").strip()
    tags = options.get("tags") or []
    if desc:
        queries.append(desc)
        if len(desc) <= 40:
            queries.append(f"{desc} 原图 出处")
    if tags:
        queries.append(" ".join(tags[:6]))
        for tag in tags[:4]:
            queries.append(tag)
    if options.get("use_default_keywords", True):
        queries.extend(split_keywords(settings.get("default_keywords", "")))
    return split_keywords(queries)[:24]


def vision_available(settings: dict) -> bool:
    return bool(settings.get("vision_enabled") and settings.get("vision_api_key") and settings.get("vision_model"))


def generate_vision_keywords(image_path: str | Path, settings: dict, log=None, timeout: float = 45.0) -> list[str]:
    """Call an OpenAI-compatible Vision endpoint and ask for multilingual search queries."""
    if not vision_available(settings):
        return []
    base = (settings.get("vision_api_base") or "https://api.openai.com/v1").rstrip("/")
    model = settings.get("vision_model") or ""
    key = settings.get("vision_api_key") or ""
    try:
        raw = Path(image_path).read_bytes()
        ext = Path(image_path).suffix.lower().lstrip(".") or "png"
        mime = "image/jpeg" if ext in ("jpg", "jpeg") else ("image/webp" if ext == "webp" else "image/png")
        data_url = f"data:{mime};base64," + base64.b64encode(raw).decode()
        prompt = (
            "Analyze this image for reverse-image-search keyword generation. Return ONLY strict JSON: "
            '{"caption":"...","tags_cn":["..."],"tags_en":["..."],"keywords":["..."]}. '
            "keywords must be 8-12 search queries mixing Chinese, English and Japanese, including "
            "subject/style/scene/outfit/color details and likely source terms such as 原图 出处, illustration, イラスト. "
            "Do not invent an author name you do not know."
        )
        payload = {
            "model": model,
            "temperature": 0.2,
            "max_tokens": 700,
            "messages": [
                {"role": "system", "content": "You are an expert image provenance researcher."},
                {"role": "user", "content": [
                    {"type": "text", "text": prompt},
                    {"type": "image_url", "image_url": {"url": data_url}},
                ]},
            ],
        }
        with httpx.Client(timeout=timeout, trust_env=True) as client:
            resp = client.post(f"{base}/chat/completions", headers={"Authorization": f"Bearer {key}"},
                               json=payload)
            resp.raise_for_status()
            content = resp.json()["choices"][0]["message"]["content"]
        content = re.sub(r"^```(?:json)?\s*|\s*```$", "", str(content).strip(), flags=re.S)
        m = re.search(r"\{.*\}", content, flags=re.S)
        obj = json.loads(m.group(0) if m else content)
        found: list[str] = []
        if isinstance(obj, dict):
            found.extend(split_keywords(obj.get("keywords")))
            cn = [str(x) for x in obj.get("tags_cn") or [] if x]
            en = [str(x) for x in obj.get("tags_en") or [] if x]
            if cn:
                found.append(" ".join(cn[:6]))
                found.append(" ".join(cn[:5]) + " 原图 出处")
            if en:
                found.append(" ".join(en[:6]) + " illustration")
            if obj.get("caption"):
                found.append(str(obj["caption"])[:80])
        found = split_keywords(found)[:14]
        if log:
            log("info", f"视觉模型生成 {len(found)} 条关键词", keywords=found)
        return found
    except Exception as exc:
        if log:
            log("warning", f"视觉模型关键词生成失败: {type(exc).__name__}: {str(exc)[:120]}")
        return []