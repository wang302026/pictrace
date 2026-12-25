"""Bing RSS search helper used for site dork discovery (no API key needed)."""
from __future__ import annotations

import html
import re
import xml.etree.ElementTree as ET
from typing import Any
from urllib.parse import quote

from .base import SearchContext


def parse_bing_rss(xml_text: str) -> list[dict]:
    out: list[dict] = []
    if not xml_text:
        return out
    try:
        root = ET.fromstring(xml_text.encode("utf-8", "ignore") if isinstance(xml_text, str) else xml_text)
    except Exception:
        return out
    channel = root.find("channel")
    if channel is None:
        return out
    for item in channel.findall("item"):
        title = (item.findtext("title") or "").strip()
        link = (item.findtext("link") or "").strip()
        desc = html.unescape(re.sub(r"<[^>]+>", "", item.findtext("description") or "")).strip()
        pub = (item.findtext("pubDate") or "").strip()
        if link:
            out.append({"title": title, "url": link, "description": desc, "published_at": pub})
    return out


def bing_rss_search(ctx: SearchContext, query: str, count: int = 30) -> list[dict]:
    url = "https://www.bing.com/search"
    text = ctx.http.get_text(
        url,
        params={"q": query, "format": "rss", "count": count},
        headers={"Accept": "application/rss+xml,application/xml,text/xml,*/*"},
        referer="https://www.bing.com/",
    )
    return parse_bing_rss(text)