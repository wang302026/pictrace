"""Adapter registry."""
from __future__ import annotations

from .base import BaseAdapter, Candidate, SearchContext, AdapterError, TaskCancelled
from .search_engines import (
    SogouImagesAdapter, YandexImagesAdapter, DuitangAdapter, HuabanAdapter, WeiboAdapter, BilibiliAdapter,
)
from .douyin import DouyinAdapter
from .xiaohongshu import XiaohongshuAdapter
from .reverse import (
    YandexReverseAdapter, SauceNaoAdapter, IqdbAdapter, Ascii2dAdapter, TraceMoeAdapter,
    BaiduReverseAdapter, GoogleLensSerpAdapter, BingVisualSearchAdapter, TinEyeApiAdapter,
)
from .booru import (
    YandeReAdapter, KonachanAdapter, DanbooruAdapter, GelbooruAdapter, SafebooruAdapter,
    ZerochanAdapter, EshuushuuAdapter,
)
from .web_dork import WebDorkAdapter, BingWebAdapter
from .pixiv_youtube import PixivAdapter, YouTubeAdapter

ADAPTER_CLASSES = [
    # Reverse image search
    YandexReverseAdapter,
    SauceNaoAdapter,
    IqdbAdapter,
    TraceMoeAdapter,
    BaiduReverseAdapter,
    Ascii2dAdapter,
    GoogleLensSerpAdapter,
    BingVisualSearchAdapter,
    TinEyeApiAdapter,
    # Chinese / global keyword channels
    SogouImagesAdapter,
    YandexImagesAdapter,
    DuitangAdapter,
    HuabanAdapter,
    WeiboAdapter,
    XiaohongshuAdapter,
    DouyinAdapter,
    BilibiliAdapter,
    PixivAdapter,
    WebDorkAdapter,
    BingWebAdapter,
    YouTubeAdapter,
    # Booru / galleries
    YandeReAdapter,
    DanbooruAdapter,
    ZerochanAdapter,
    KonachanAdapter,
    GelbooruAdapter,
    SafebooruAdapter,
    EshuushuuAdapter,
]

ADAPTERS: dict[str, BaseAdapter] = {cls().id: cls() for cls in ADAPTER_CLASSES}


def list_platforms() -> list[dict]:
    return [adapter.metadata() for adapter in ADAPTERS.values()]


def get_adapters(enabled_ids: list[str] | None = None) -> tuple[list[BaseAdapter], list[str]]:
    """Return adapters to run plus unknown ids. None -> default-enabled set."""
    unknown: list[str] = []
    if enabled_ids is None:
        return [a for a in ADAPTERS.values() if a.default_enabled], []
    selected: list[BaseAdapter] = []
    for raw in enabled_ids:
        pid = str(raw).strip()
        if not pid:
            continue
        if pid in ADAPTERS:
            if ADAPTERS[pid] not in selected:
                selected.append(ADAPTERS[pid])
        elif pid not in ("__none__",):
            unknown.append(pid)
    return selected, unknown


__all__ = [
    "BaseAdapter", "Candidate", "SearchContext", "AdapterError", "TaskCancelled",
    "ADAPTERS", "list_platforms", "get_adapters",
    "YandeReAdapter", "DouyinAdapter", "XiaohongshuAdapter", "BilibiliAdapter",
]