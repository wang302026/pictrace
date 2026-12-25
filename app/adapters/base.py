"""Adapter base types, search context and registry."""
from __future__ import annotations

import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Optional

from ..config import AppConfig


class AdapterError(RuntimeError):
    pass


class TaskCancelled(RuntimeError):
    pass


@dataclass
class Candidate:
    platform: str
    kind: str = "image"  # image | video
    title: str = ""
    page_url: str = ""
    image_url: str = ""  # image asset, or video thumbnail/cover
    video_url: str = ""
    author: str = ""
    published_at: str = ""
    query: str = ""
    source: str = ""
    external_id: str = ""
    thumb_url: str = ""
    extra: dict = field(default_factory=dict)
    similarity_hint: Optional[float] = None

    def to_dict(self) -> dict:
        return {
            "id": None,
            "platform": self.platform,
            "kind": self.kind,
            "title": self.title,
            "page_url": self.page_url,
            "image_url": self.image_url,
            "thumb_url": self.thumb_url or self.image_url,
            "video_url": self.video_url,
            "author": self.author,
            "published_at": self.published_at,
            "query": self.query,
            "source": self.source,
            "external_id": self.external_id,
            "extra": self.extra,
            "raw": {"source": self.source, "external_id": self.external_id, "extra": self.extra},
        }

    def dedupe_key(self) -> tuple:
        return (
            self.platform,
            self.kind,
            self.page_url.strip(),
            self.image_url.strip(),
            self.video_url.strip(),
        )


class SearchContext:
    def __init__(
        self,
        *,
        config: AppConfig,
        db: Any,
        task_id: str,
        target: Any,
        image_path: Path,
        image_bytes: bytes,
        image_url: str,
        options: dict,
        settings: dict,
        queries: list[str],
        booru_tags: list[str],
        http: Any,
        cancel_event: threading.Event,
    ):
        self.config = config
        self.db = db
        self.task_id = task_id
        self.target = target
        self.image_path = image_path
        self.image_bytes = image_bytes
        self.image_url = image_url or ""
        self.options = options
        self.settings = settings
        self.queries = queries
        self.booru_tags = booru_tags
        self.http = http
        self.cancel_event = cancel_event
        self.deadline = time.monotonic() + float(options.get("adapter_timeout", 120))

    def log(self, level: str, message: str, **data: Any) -> None:
        try:
            self.db.add_log(self.task_id, level, message, data)
        except Exception:
            pass

    def info(self, message: str, **data: Any) -> None:
        self.log("info", message, **data)

    def warning(self, message: str, **data: Any) -> None:
        self.log("warning", message, **data)

    def error(self, message: str, **data: Any) -> None:
        self.log("error", message, **data)

    def debug(self, message: str, **data: Any) -> None:
        self.log("debug", message, **data)

    @property
    def cancelled(self) -> bool:
        return self.cancel_event.is_set()

    def expired(self) -> bool:
        return time.monotonic() > self.deadline

    def remaining(self) -> float:
        return max(0.0, self.deadline - time.monotonic())

    def check_budget(self) -> bool:
        if self.cancelled:
            raise TaskCancelled("task cancelled")
        return not self.expired()

    @property
    def max_results(self) -> int:
        return max(1, min(500, int(self.options.get("max_results_per_platform", 80))))

    @property
    def max_pages(self) -> int:
        return max(1, min(10, int(self.options.get("max_pages", 2))))

    @property
    def max_queries(self) -> int:
        return max(1, min(30, int(self.options.get("max_queries_per_platform", 6))))

    def cookie(self, key: str) -> str:
        val = self.settings.get(key, "")
        return val if isinstance(val, str) else ""

    def current_queries(self) -> list[str]:
        return list(self.queries[: self.max_queries])


class BaseAdapter:
    id: str = "base"
    name: str = "Base"
    category: str = "general"  # reverse | image | video | social | booru | dork
    kinds: tuple[str, ...] = ("image",)
    needs_auth: bool = False
    default_enabled: bool = False
    description: str = ""
    search_modes: tuple[str, ...] = ("keyword",)
    auth_note: str = ""
    cookie_setting: str = ""
    api_key_setting: str = ""
    homepage: str = ""

    def metadata(self) -> dict:
        return {
            "id": self.id,
            "name": self.name,
            "category": self.category,
            "kinds": list(self.kinds),
            "needs_auth": self.needs_auth,
            "default_enabled": self.default_enabled,
            "description": self.description,
            "search_modes": list(self.search_modes),
            "auth_note": self.auth_note,
            "cookie_setting": self.cookie_setting,
            "api_key_setting": self.api_key_setting,
            "homepage": self.homepage,
        }

    def availability(self, settings: dict) -> tuple[bool, str]:
        return True, ""

    def search(self, ctx: SearchContext) -> list[Candidate]:
        raise NotImplementedError

    def prepare_video(self, cand: Candidate, ctx: SearchContext) -> Optional[tuple[str, dict]]:
        url = cand.video_url or ""
        if not url:
            return None
        return url, cand.extra.get("headers") or {}

    def enrich_candidate(self, cand: Candidate, ctx: SearchContext) -> Candidate:
        return cand