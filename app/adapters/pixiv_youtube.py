"""Pixiv and YouTube adapters (cookie / yt-dlp optional)."""
from __future__ import annotations

import re
from typing import Optional
from urllib.parse import quote

from .base import BaseAdapter, Candidate, SearchContext
from .util import clean_text


class PixivAdapter(BaseAdapter):
    id = "pixiv"
    name = "Pixiv"
    category = "image"
    kinds = ("image",)
    needs_auth = False
    default_enabled = True
    description = "Pixiv 插画搜索 AJAX 接口（可匿名尝试；配置 pixiv_cookie 提高成功率）；pixiv 图片下载必须带 Referer。"
    homepage = "https://www.pixiv.net/"
    search_modes = ("keyword",)
    cookie_setting = "pixiv_cookie"
    auth_note = "可选配置 pixiv_cookie；部分搜索接口在无登录态时可能返回 403。"

    def search(self, ctx: SearchContext) -> list[Candidate]:
        out: list[Candidate] = []
        seen: set[str] = set()
        cookie = ctx.cookie("pixiv_cookie")
        headers = {"Referer": "https://www.pixiv.net/", "Accept": "application/json"}
        if cookie:
            headers["Cookie"] = cookie
        for q in ctx.current_queries():
            if not ctx.check_budget() or len(out) >= ctx.max_results:
                break
            for page in range(1, ctx.max_pages + 1):
                if not ctx.check_budget() or len(out) >= ctx.max_results:
                    break
                try:
                    data = ctx.http.get_json(
                        "https://www.pixiv.net/ajax/search/illustrations/" + quote(q),
                        params={"word": q, "order": "date_d", "mode": "all", "p": page,
                                "s_mode": "s_tag_full", "type": "illust_and_ugoira", "lang": "zh"},
                        headers=headers, referer="https://www.pixiv.net/",
                    )
                except Exception as exc:
                    ctx.warning(f"[Pixiv] 搜索失败 (可能需登录 Cookie): {exc}", query=q)
                    break
                if not isinstance(data, dict) or data.get("error"):
                    ctx.warning(f"[Pixiv] 接口返回错误: {str(data)[:120]}")
                    break
                body = data.get("body") or {}
                arr = ((body.get("illustManga") or {}).get("data") or
                       (body.get("illust") or {}).get("data") or [])
                if not arr:
                    break
                for it in arr:
                    if not isinstance(it, dict):
                        continue
                    iid = str(it.get("id") or "")
                    img = it.get("url") or ""
                    if not iid or not img or iid in seen:
                        continue
                    seen.add(iid)
                    out.append(Candidate(
                        platform="pixiv", kind="image",
                        title=clean_text(it.get("title") or "", 300),
                        page_url=f"https://www.pixiv.net/artworks/{iid}",
                        image_url=img, thumb_url=img,
                        author=str(it.get("userName") or ""),
                        query=q, source="pixiv", external_id=iid,
                        extra={"user_id": it.get("userId"), "width": it.get("width"), "height": it.get("height"),
                               "referer": "https://www.pixiv.net/",
                               "headers": {"Referer": "https://www.pixiv.net/"},
                               "illust_type": it.get("illustType")},
                    ))
                    if len(out) >= ctx.max_results:
                        break
        return out


class YouTubeAdapter(BaseAdapter):
    id = "youtube"
    name = "YouTube"
    category = "video"
    kinds = ("video",)
    needs_auth = False
    default_enabled = False
    description = "通过 yt-dlp 执行 ytsearch 发现视频并下载低清流做逐帧比对；需容器内含 yt-dlp 且网络可达 YouTube。"
    homepage = "https://www.youtube.com/"
    search_modes = ("keyword", "video_scan")

    def availability(self, settings: dict) -> tuple[bool, str]:
        try:
            import yt_dlp  # noqa: F401
            return True, ""
        except Exception:
            return False, "未安装 yt-dlp（请使用 Docker 镜像或 pip install yt-dlp）"

    def search(self, ctx: SearchContext) -> list[Candidate]:
        try:
            import yt_dlp
        except Exception:
            ctx.warning("[YouTube] yt-dlp 不可用，跳过")
            return []
        out: list[Candidate] = []
        seen: set[str] = set()
        per_query = max(3, min(15, ctx.max_results // max(1, min(len(ctx.current_queries()), 3)) or 8))
        for q in ctx.current_queries()[:3]:
            if not ctx.check_budget() or len(out) >= ctx.max_results:
                break
            opts = {"quiet": True, "no_warnings": True, "extract_flat": "in_playlist",
                    "skip_download": True, "playlistend": per_query, "socket_timeout": 15, "retries": 1}
            try:
                with yt_dlp.YoutubeDL(opts) as ydl:
                    info = ydl.extract_info(f"ytsearch{per_query}:{q}", download=False)
            except Exception as exc:
                ctx.warning(f"[YouTube] 搜索失败: {exc}", query=q)
                continue
            for it in (info or {}).get("entries") or []:
                if not isinstance(it, dict):
                    continue
                vid = str(it.get("id") or "")
                if not vid or vid in seen:
                    continue
                seen.add(vid)
                page = it.get("webpage_url") or f"https://www.youtube.com/watch?v={vid}"
                thumb = it.get("thumbnail") or ""
                if not thumb and it.get("thumbnails"):
                    thumb = (it["thumbnails"][-1] or {}).get("url") or ""
                out.append(Candidate(
                    platform="youtube", kind="video", title=clean_text(it.get("title") or "", 300),
                    page_url=page, image_url=thumb, thumb_url=thumb,
                    author=str(it.get("uploader") or it.get("channel") or ""),
                    query=q, source="youtube", external_id=vid,
                    extra={"duration": it.get("duration"), "view_count": it.get("view_count")},
                ))
                if len(out) >= ctx.max_results:
                    break
        return out

    def prepare_video(self, cand: Candidate, ctx: SearchContext) -> Optional[tuple[str, dict]]:
        # Let the pipeline use yt-dlp on page_url
        return None