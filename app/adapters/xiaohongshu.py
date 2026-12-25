"""Xiaohongshu adapter (cookie-based web search + note detail carousel expansion)."""
from __future__ import annotations

from typing import Any, Optional

from .base import BaseAdapter, Candidate, SearchContext
from .util import extract_balanced_json, clean_text, walk_dicts


def _cover_url(cover: Any) -> str:
    if isinstance(cover, str):
        return cover
    if isinstance(cover, dict):
        for key in ("urlDefault", "url", "urlPre", "thumbnail"):
            val = cover.get(key)
            if isinstance(val, str) and val.startswith("http"):
                return val
        for item in (cover.get("infoList") or []):
            if isinstance(item, dict):
                for key in ("urlDefault", "url", "urlPre"):
                    val = item.get(key)
                    if isinstance(val, str) and val.startswith("http"):
                        return val
    return ""


def _image_urls_from_item(item: Any) -> list[str]:
    urls: list[str] = []
    if isinstance(item, str):
        return [item] if item.startswith("http") else []
    if isinstance(item, dict):
        for key in ("urlDefault", "url", "urlPre", "masterUrl", "original", "src"):
            val = item.get(key)
            if isinstance(val, str) and val.startswith("http"):
                urls.append(val)
        for sub in (item.get("infoList") or []):
            if isinstance(sub, dict):
                for key in ("urlDefault", "url", "urlPre"):
                    val = sub.get(key)
                    if isinstance(val, str) and val.startswith("http"):
                        urls.append(val)
    out, seen = [], set()
    for u in urls:
        if u not in seen:
            seen.add(u)
            out.append(u)
    return out


def _extract_note_card(nc: dict, root: dict, q: str = "") -> Optional[dict]:
    note_id = nc.get("noteId") or nc.get("id") or root.get("id") or ""
    if not note_id or not isinstance(note_id, str) or len(note_id) < 16:
        return None
    cover = _cover_url(nc.get("cover") or root.get("cover"))
    title = clean_text(nc.get("displayTitle") or nc.get("title") or root.get("displayTitle") or "")
    if not cover and not title:
        return None
    user = nc.get("user") or {}
    return {
        "note_id": note_id,
        "title": title,
        "cover": cover,
        "author": user.get("nickname") or user.get("nickName") or "",
        "xsec_token": nc.get("xsecToken") or root.get("xsecToken") or "",
        "type": nc.get("type") or "normal",
        "query": q,
        "extra": {"interact": nc.get("interactInfo") or {}},
    }


def parse_xhs_search_html(text: str) -> dict:
    state = extract_balanced_json(text, "window.__INITIAL_STATE__=", replace_undefined=True)
    notes: list[dict] = []
    seen: set[str] = set()
    if isinstance(state, (dict, list)):
        for d in walk_dicts(state):
            nc = d.get("noteCard")
            if isinstance(nc, dict):
                card = _extract_note_card(nc, d)
                if card and card["note_id"] not in seen:
                    seen.add(card["note_id"])
                    notes.append(card)
                continue
            # Sometimes search items are flat dicts with noteId + cover
            if "noteId" in d and ("cover" in d or "displayTitle" in d) and not d.get("imageList"):
                card = _extract_note_card(d, d)
                if card and card["note_id"] not in seen:
                    seen.add(card["note_id"])
                    notes.append(card)
    lowered = (text or "").lower()
    blocked = False
    reason = ""
    if not notes:
        if "captcha" in lowered or "扫码验证" in text or "website-login" in lowered or "请使用已登录该账号" in text:
            blocked = True
            reason = "触发小红书风控/扫码验证，需更新 Cookie 或稍后重试"
        elif "请求太频繁" in text or "login" in lowered and len(text) < 8000:
            blocked = True
            reason = "小红书请求受限/需要登录 Cookie"
    return {"notes": notes, "blocked": blocked, "reason": reason, "has_state": isinstance(state, (dict, list))}


def parse_xhs_note_detail(state: Any, note_id: str) -> dict:
    """Find note detail in __INITIAL_STATE__ (noteDetailMap / noteData)."""
    detail: dict = {}
    candidates = []
    if isinstance(state, dict):
        ndm = ((state.get("note") or {}).get("noteDetailMap") if isinstance(state.get("note"), dict) else None) or {}
        if isinstance(ndm, dict):
            if note_id in ndm:
                entry = ndm[note_id]
                if isinstance(entry, dict) and isinstance(entry.get("note"), dict):
                    candidates.append(entry["note"])
            for v in ndm.values():
                if isinstance(v, dict) and isinstance(v.get("note"), dict):
                    candidates.append(v["note"])
        if isinstance(state.get("noteData"), dict):
            candidates.append(state["noteData"])
        for d in walk_dicts(state, depth=10):
            if d.get("noteId") == note_id and ("imageList" in d or "video" in d or "desc" in d):
                candidates.append(d)
    for c in candidates:
        if c.get("imageList") or c.get("video"):
            detail = c
            break
    if not detail and candidates:
        detail = candidates[0]
    if not detail:
        return {}
    images: list[str] = []
    for im in detail.get("imageList") or []:
        images.extend(_image_urls_from_item(im))
    if not images:
        for im in detail.get("images") or []:
            images.extend(_image_urls_from_item(im))
    # dedupe preserving order
    images = list(dict.fromkeys(images))
    video_url = ""
    video = detail.get("video") or {}
    if isinstance(video, dict):
        media = video.get("media") or {}
        stream = media.get("stream") if isinstance(media, dict) else None
        if isinstance(stream, dict):
            for codec in ("h264", "h265", "av1"):
                arr = stream.get(codec) or []
                for item in arr if isinstance(arr, list) else []:
                    if not isinstance(item, dict):
                        continue
                    u = item.get("masterUrl") or item.get("master_url") or ""
                    if not u:
                        bu = item.get("backupUrls") or []
                        u = bu[0] if bu else ""
                    if u:
                        video_url = u
                        break
                if video_url:
                    break
        if not video_url:
            consumer = video.get("consumer") or {}
            key = consumer.get("originVideoKey") if isinstance(consumer, dict) else ""
            if key:
                video_url = f"https://sns-video-bd.xhscdn.com/{key}"
    user = detail.get("user") or {}
    return {
        "note_id": note_id,
        "title": clean_text(detail.get("title") or ""),
        "desc": clean_text(detail.get("desc") or ""),
        "author": user.get("nickname") or user.get("nickName") or "",
        "images": images,
        "video_url": video_url,
        "type": detail.get("type") or ("video" if video_url else "normal"),
        "published_at": str(detail.get("time") or detail.get("lastUpdateTime") or ""),
    }


class XiaohongshuAdapter(BaseAdapter):
    id = "xiaohongshu"
    name = "小红书"
    category = "social"
    kinds = ("image", "video")
    needs_auth = True
    default_enabled = True
    description = "小红书网页搜索 + 笔记弹层配图展开（不只比对封面，会抓取笔记正文全部配图）；受登录和风控影响，请在设置中配置小红书 Cookie。"
    homepage = "https://www.xiaohongshu.com/"
    search_modes = ("keyword", "note_detail", "video_scan")
    cookie_setting = "xiaohongshu_cookie"
    auth_note = "需配置 xiaohongshu_cookie（浏览器登录后复制完整 Cookie）；触发扫码验证时该渠道会自动跳过。"

    def _headers(self, ctx: SearchContext) -> dict:
        headers = {"Referer": "https://www.xiaohongshu.com/", "Accept-Language": "zh-CN,zh;q=0.9"}
        cookie = ctx.cookie("xiaohongshu_cookie")
        if cookie:
            headers["Cookie"] = cookie
        return headers

    def resolve_note(self, ctx: SearchContext, note_id: str, xsec_token: str = "") -> dict:
        cache = ctx.options.setdefault("_xhs_detail_cache", {})
        if note_id in cache:
            return cache[note_id]
        params = {}
        if xsec_token:
            params = {"xsec_token": xsec_token, "xsec_source": "pc_search"}
        html_text = ""
        try:
            html_text = ctx.http.get_text(
                f"https://www.xiaohongshu.com/explore/{note_id}",
                params=params, headers=self._headers(ctx), timeout=20,
            )
        except Exception as exc:
            ctx.warning(f"[小红书] 笔记详情请求失败 {note_id}: {exc}")
            cache[note_id] = {}
            return {}
        state = extract_balanced_json(html_text, "window.__INITIAL_STATE__=", replace_undefined=True)
        detail = parse_xhs_note_detail(state, note_id) if state else {}
        if not detail:
            low = (html_text or "").lower()
            if "captcha" in low or "扫码验证" in html_text or "登录" in html_text[:5000]:
                ctx.warning(f"[小红书] 笔记详情触发登录/风控: {note_id}")
        cache[note_id] = detail
        return detail

    def search(self, ctx: SearchContext) -> list[Candidate]:
        out: list[Candidate] = []
        seen_note: set[str] = set()
        expanded = 0
        max_expand = int(ctx.options.get("max_note_expansions", 15) or 0)
        expand_enabled = bool(ctx.options.get("expand_notes", True))
        if not ctx.cookie("xiaohongshu_cookie"):
            ctx.warning("[小红书] 未配置 Cookie，网页搜索很可能只返回登录/验证页；建议在设置中填写 xiaohongshu_cookie")
        blocked_count = 0
        for q in ctx.current_queries():
            if not ctx.check_budget() or len(out) >= ctx.max_results:
                break
            for page in range(1, ctx.max_pages + 1):
                if not ctx.check_budget() or len(out) >= ctx.max_results:
                    break
                try:
                    html_text = ctx.http.get_text(
                        "https://www.xiaohongshu.com/search_result",
                        params={"keyword": q, "source": "web_explore_feed", **({"page": page} if page > 1 else {})},
                        headers=self._headers(ctx), timeout=20,
                    )
                except Exception as exc:
                    ctx.warning(f"[小红书] 搜索失败: {exc}", query=q, page=page)
                    break
                parsed = parse_xhs_search_html(html_text)
                if parsed["blocked"] and not parsed["notes"]:
                    blocked_count += 1
                    ctx.warning(f"[小红书] {parsed['reason']}，本轮停止该渠道")
                    if blocked_count >= 1:
                        return out
                    break
                new_notes = [n for n in parsed["notes"] if n["note_id"] not in seen_note]
                if not new_notes:
                    break
                for note in new_notes:
                    if note["note_id"] not in seen_note:
                        seen_note.add(note["note_id"])
                    if len(out) >= ctx.max_results:
                        break
                    cover = note["cover"]
                    page_url = f"https://www.xiaohongshu.com/explore/{note['note_id']}"
                    detail: dict = {}
                    if expand_enabled and expanded < max_expand and note["type"] != "video":
                        detail = self.resolve_note(ctx, note["note_id"], note.get("xsec_token", ""))
                        if detail:
                            expanded += 1
                    if detail and detail.get("images"):
                        for idx, img in enumerate(detail["images"]):
                            if len(out) >= ctx.max_results:
                                break
                            out.append(Candidate(
                                platform="xiaohongshu", kind="image",
                                title=detail.get("title") or detail.get("desc") or note["title"],
                                page_url=page_url, image_url=img, thumb_url=img,
                                author=detail.get("author") or note["author"],
                                published_at=detail.get("published_at") or "",
                                query=q, source="xiaohongshu",
                                external_id=f"{note['note_id']}_{idx}",
                                extra={"note_id": note["note_id"], "image_index": idx,
                                       "expanded_from_note": True,
                                       "referer": "https://www.xiaohongshu.com/"},
                            ))
                    elif detail and detail.get("video_url"):
                        out.append(Candidate(
                            platform="xiaohongshu", kind="video",
                            title=detail.get("title") or detail.get("desc") or note["title"],
                            page_url=page_url, image_url=cover, thumb_url=cover,
                            video_url=detail["video_url"],
                            author=detail.get("author") or note["author"], query=q,
                            source="xiaohongshu", external_id=note["note_id"],
                            extra={"note_id": note["note_id"],
                                   "headers": {"Referer": "https://www.xiaohongshu.com/"},
                                   "referer": "https://www.xiaohongshu.com/"},
                        ))
                    elif cover:
                        kind = "video" if note.get("type") == "video" else "image"
                        out.append(Candidate(
                            platform="xiaohongshu", kind=kind, title=note["title"],
                            page_url=page_url, image_url=cover, thumb_url=cover,
                            author=note["author"], query=q, source="xiaohongshu",
                            external_id=note["note_id"],
                            extra={"note_id": note["note_id"], "xsec_token": note.get("xsec_token", ""),
                                   "expanded_from_note": False,
                                   "headers": {"Referer": "https://www.xiaohongshu.com/"},
                                   "referer": "https://www.xiaohongshu.com/"},
                        ))
        return out

    def prepare_video(self, cand: Candidate, ctx: SearchContext) -> Optional[tuple[str, dict]]:
        if cand.video_url:
            return cand.video_url, {"Referer": "https://www.xiaohongshu.com/"}
        note_id = cand.external_id or cand.extra.get("note_id")
        if not note_id:
            return None
        detail = self.resolve_note(ctx, note_id, cand.extra.get("xsec_token", ""))
        url = detail.get("video_url") if detail else ""
        if url:
            cand.video_url = url
            return url, {"Referer": "https://www.xiaohongshu.com/"}
        return None