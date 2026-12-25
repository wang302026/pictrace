"""Douyin adapter: Bing-dork ID discovery + iesdouyin share-page resolver."""
from __future__ import annotations

import json
import re
import time
from datetime import datetime, timezone
from typing import Any, Optional
from urllib.parse import quote

from .base import BaseAdapter, Candidate, SearchContext
from .bing_util import bing_rss_search
from .util import extract_balanced_json, clean_text


def parse_douyin_share_html(text: str) -> Optional[dict]:
    data = extract_balanced_json(text, "window._ROUTER_DATA = ")
    if not isinstance(data, dict):
        return None
    loader = data.get("loaderData") or {}
    if not isinstance(loader, dict):
        return None
    # Prefer video_(id)/page but accept any page containing videoInfoRes
    page = None
    for k, v in loader.items():
        if isinstance(v, dict) and v.get("videoInfoRes"):
            page = v
            if "video_" in str(k):
                break
    if not page:
        return None
    arr = (page.get("videoInfoRes") or {}).get("item_list") or []
    return arr[0] if arr and isinstance(arr[0], dict) else None


def _first_url(obj: Any) -> str:
    if isinstance(obj, str):
        return obj
    if isinstance(obj, dict):
        for key in ("url_list", "urlList", "download_url_list", "uri"):
            val = obj.get(key)
            if isinstance(val, list) and val:
                for item in val:
                    if isinstance(item, str) and item.startswith("http"):
                        return item.replace("http://", "https://")
            elif isinstance(val, str) and val.startswith("http"):
                return val
        for key in ("url", "src"):
            if isinstance(obj.get(key), str):
                return obj[key]
    if isinstance(obj, list):
        for item in obj:
            u = _first_url(item)
            if u:
                return u
    return ""


def parse_douyin_item(item: dict, aweme_id: str) -> list[Candidate]:
    desc = clean_text(item.get("desc") or "", 400)
    author_obj = item.get("author") or {}
    author = author_obj.get("nickname") or ""
    ct = item.get("create_time")
    published = ""
    if isinstance(ct, (int, float)) and ct > 0:
        try:
            published = datetime.fromtimestamp(ct, tz=timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
        except Exception:
            published = str(ct)
    out: list[Candidate] = []
    images = item.get("images") or []
    if isinstance(images, list) and images:
        for idx, im in enumerate(images):
            url = _first_url(im)
            if not url:
                continue
            out.append(Candidate(
                platform="douyin", kind="image", title=desc,
                page_url=f"https://www.douyin.com/note/{aweme_id}",
                image_url=url, thumb_url=url, author=author, published_at=published,
                source="douyin", external_id=f"{aweme_id}_{idx}",
                extra={"aweme_id": aweme_id, "image_index": idx, "referer": "https://www.douyin.com/",
                       "headers": {"Referer": "https://www.douyin.com/"}},
            ))
        return out
    video = item.get("video") or {}
    cover = _first_url(video.get("cover")) or _first_url(video.get("origin_cover")) or _first_url(video.get("dynamic_cover")) or ""
    play = (
        _first_url(video.get("play_addr")) or _first_url(video.get("play_addr_h264")) or
        _first_url(video.get("play_addr_265")) or _first_url(video.get("download_addr")) or ""
    )
    duration = 0.0
    if isinstance(video.get("duration"), (int, float)):
        duration = float(video["duration"]) / 1000.0
    out.append(Candidate(
        platform="douyin", kind="video", title=desc,
        page_url=f"https://www.douyin.com/video/{aweme_id}",
        image_url=cover, thumb_url=cover, video_url=play, author=author, published_at=published,
        source="douyin", external_id=aweme_id,
        extra={"aweme_id": aweme_id, "duration": duration, "cover": cover,
               "referer": "https://www.douyin.com/",
               "headers": {"Referer": "https://www.douyin.com/"}},
    ))
    return out


def extract_aweme_ids(text: str) -> list[str]:
    ids = re.findall(r"(?:/video/|/note/|/share/video/|aweme_id[\"'=:\s]+)(\d{15,20})", text or "")
    for m in re.finditer(r"(\d{19})", text or ""):
        ids.append(m.group(1))
    out, seen = [], set()
    for aweme_id in ids:
        if aweme_id not in seen:
            seen.add(aweme_id)
            out.append(aweme_id)
    return out


class DouyinAdapter(BaseAdapter):
    id = "douyin"
    name = "抖音"
    category = "video"
    kinds = ("image", "video")
    needs_auth = False
    default_enabled = True
    description = "通过 Bing 站点检索发现抖音作品，再解析 iesdouyin 分享页获取图集全部原图或视频直链；无需登录，Cookie 可提高稳定性。"
    homepage = "https://www.douyin.com/"
    search_modes = ("keyword", "share_page", "video_scan")
    cookie_setting = "douyin_cookie"

    def _headers(self, ctx: SearchContext) -> dict:
        headers = {
            "User-Agent": "Mozilla/5.0 (iPhone; CPU iPhone OS 17_0 like Mac OS X) AppleWebKit/605.1.15 "
                          "(KHTML, like Gecko) Version/17.0 Mobile/15E148 Safari/604.1",
            "Accept-Language": "zh-CN,zh;q=0.9",
        }
        cookie = ctx.cookie("douyin_cookie")
        if cookie:
            headers["Cookie"] = cookie
        return headers

    def resolve_id(self, ctx: SearchContext, aweme_id: str) -> list[Candidate]:
        headers = self._headers(ctx)
        text = ""
        try:
            text = ctx.http.get_text(f"https://www.iesdouyin.com/share/video/{aweme_id}/", headers=headers, timeout=20)
        except Exception as exc:
            ctx.warning(f"[抖音] 分享页请求失败 {aweme_id}: {exc}")
            return []
        item = parse_douyin_share_html(text)
        if not item:
            # Common anti-bot challenge response is tiny HTML; try once via douyin share path
            try:
                text = ctx.http.get_text(f"https://www.douyin.com/share/video/{aweme_id}/", headers=headers, timeout=20)
                item = parse_douyin_share_html(text)
            except Exception:
                item = None
        if not item:
            ctx.warning(f"[抖音] 分享页未解析到作品数据（可能触发风控）: {aweme_id}")
            return []
        return parse_douyin_item(item, aweme_id)

    def search(self, ctx: SearchContext) -> list[Candidate]:
        out: list[Candidate] = []
        seen_ids: set[str] = set()
        queried_ids: set[str] = set()
        for q in ctx.current_queries():
            if not ctx.check_budget() or len(out) >= ctx.max_results:
                break
            urls: list[str] = []
            try:
                rss = bing_rss_search(ctx, f"site:douyin.com {q}", count=25)
                urls.extend([r["url"] for r in rss if "douyin.com" in r.get("url", "")])
            except Exception as exc:
                ctx.warning(f"[抖音] Bing 站点发现失败: {exc}", query=q)
            # optional direct search HTML harvest
            if not urls:
                try:
                    html_text = ctx.http.get_text(
                        "https://www.douyin.com/search/" + quote(q),
                        params={"type": "general"}, headers=self._headers(ctx),
                    )
                    for aid in extract_aweme_ids(html_text)[:10]:
                        urls.append(f"https://www.douyin.com/video/{aid}")
                except Exception as exc:
                    ctx.debug(f"[抖音] 网页搜索不可用: {exc}")
            for u in urls:
                if not ctx.check_budget() or len(out) >= ctx.max_results:
                    break
                for aid in extract_aweme_ids(u):
                    if aid in seen_ids:
                        continue
                    seen_ids.add(aid)
                    cands = self.resolve_id(ctx, aid)
                    for c in cands:
                        c.query = q
                        out.append(c)
                    if len(out) >= ctx.max_results:
                        break
        return out

    def prepare_video(self, cand: Candidate, ctx: SearchContext) -> Optional[tuple[str, dict]]:
        if cand.video_url:
            return cand.video_url, {"Referer": "https://www.douyin.com/"}
        return None