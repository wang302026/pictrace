"""Keyword image/video adapters: Sogou, Yandex Images, Duitang, Huaban, Weibo, Bilibili."""
from __future__ import annotations

import html
import json
import re
import time

import cv2
import numpy as np
from typing import Any, Optional
from urllib.parse import quote, urljoin

from .base import BaseAdapter, Candidate, SearchContext, AdapterError

UA_DEFAULT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/122.0 Safari/537.36"
)


def _clean_text(value: str, limit: int = 300) -> str:
    if not value:
        return ""
    txt = str(value)
    # Some search pages embed HTML inside double-escaped JSON (\u003Cem\u003E).
    txt = (txt.replace("\\u003C", "<").replace("\\u003c", "<")
              .replace("\\u003E", ">").replace("\\u003e", ">")
              .replace('\\"', '"'))
    txt = re.sub(r"<[^>]+>", "", txt)
    txt = html.unescape(txt)
    txt = re.sub(r"\s+", " ", txt).strip()
    return txt[:limit]


def _extract_balanced_json(text: str, start_marker: str) -> Any:
    i = text.find(start_marker)
    if i < 0:
        return None
    raw = text[i + len(start_marker):].lstrip()
    decoder = json.JSONDecoder()
    try:
        obj, _ = decoder.raw_decode(raw)
        return obj
    except Exception:
        return None


# --------------------------------------------------------------------------- Sogou
def parse_sogou_html(text: str) -> tuple[list[dict], int]:
    obj = _extract_balanced_json(text, "window.__INITIAL_STATE__=")
    items: list[dict] = []
    total = 0
    if not isinstance(obj, dict):
        return items, total
    sl = obj.get("searchList") or {}
    total = int(sl.get("totalNum") or 0)
    arr = sl.get("searchList") or []
    for it in arr:
        if not isinstance(it, dict):
            continue
        img = (it.get("oriPicUrl") or it.get("thumbUrl") or "").replace("\\u002F", "/")
        if not img:
            continue
        img = img.replace("\\/", "/")
        thumb = (it.get("thumbUrl") or img).replace("\\u002F", "/").replace("\\/", "/")
        page = (it.get("url") or it.get("link") or "").replace("\\u002F", "/").replace("\\/", "/")
        items.append({
            "img": img,
            "thumb": thumb,
            "title": _clean_text(it.get("title") or it.get("titleHighLight") or ""),
            "page": page,
        })
    return items, total


class SogouImagesAdapter(BaseAdapter):
    id = "sogou_images"
    name = "搜狗图片"
    category = "image"
    default_enabled = True
    description = "搜狗图片关键词搜索，解析页面初始状态；国内图片搬运/头像合集覆盖较好，无需登录。"
    homepage = "https://pic.sogou.com/"
    search_modes = ("keyword",)

    def search(self, ctx: SearchContext) -> list[Candidate]:
        out: list[Candidate] = []
        seen: set[str] = set()
        headers = {"Referer": "https://pic.sogou.com/"}
        queries = ctx.current_queries()
        per_query = max(20, ctx.max_results // max(1, min(len(queries), 4)))
        for q in queries:
            if not ctx.check_budget() or len(out) >= ctx.max_results:
                break
            q_before = len(out)
            start = 0
            pages = 0
            while pages < ctx.max_pages and len(out) < ctx.max_results and len(out) - q_before < per_query and ctx.check_budget():
                try:
                    resp = ctx.http.request(
                        "GET", "https://pic.sogou.com/pics",
                        params={"query": q, **({"start": start} if start else {})},
                        headers=headers,
                    )
                    items, total = parse_sogou_html(resp.text)
                except Exception as exc:
                    ctx.warning(f"[搜狗图片] 请求失败: {exc}", query=q)
                    break
                if not items:
                    break
                for ii, it in enumerate(items):
                    rank = start + ii + 1
                    if it["img"] in seen:
                        continue
                    seen.add(it["img"])
                    out.append(Candidate(
                        platform="sogou_images",
                        kind="image",
                        title=it["title"],
                        page_url=it["page"],
                        image_url=it["img"],
                        thumb_url=it["thumb"],
                        query=q,
                        source="sogou_images",
                        extra={"search_engine": "sogou", "referer": "https://pic.sogou.com/", "search_rank": rank},
                    ))
                    if len(out) >= ctx.max_results or len(out) - q_before >= per_query:
                        break
                pages += 1
                got = len(items)
                if got < 40 or (total and start + got >= total) or len(out) - q_before >= per_query:
                    break
                start += got
        return out


# --------------------------------------------------------------------------- Yandex Images
def parse_yandex_html(text: str) -> list[dict]:
    items: list[dict] = []
    seen: set[str] = set()
    parts = text.split('"image":"//avatars.mds.yandex.net')[1:]
    for part in parts:
        im = re.search(r'^([^"]+)', part)
        if not im:
            continue
        thumb = "https://avatars.mds.yandex.net" + im.group(1).replace("\\u0026", "&").replace("\\/", "/")
        om = re.search(r'"origUrl":"([^"]+)"', part[:8000])
        if not om:
            continue
        orig = html.unescape(om.group(1)).replace("\\u0026", "&").replace("\\/", "/")
        if not orig or orig in seen:
            continue
        seen.add(orig)
        tm = (
            re.search(r'"snippet":\{"title":"([^"]{0,300})","domain":"([^"]+)","url":"([^"]+)"', part[:8000])
            or re.search(r'"snippet":\{"title":"([^"]+)","domain":"([^"]+)"', part[:8000])
        )
        title = html.unescape(tm.group(1)) if tm else ""
        domain = tm.group(2) if tm else ""
        page = html.unescape(tm.group(3)) if tm and tm.lastindex and tm.lastindex >= 3 else ""
        items.append({"orig": orig, "thumb": thumb, "title": _clean_text(title), "domain": domain, "page": page})
    return items


class YandexImagesAdapter(BaseAdapter):
    id = "yandex_images"
    name = "Yandex 图片"
    category = "image"
    kinds = ("image",)
    default_enabled = True
    description = "Yandex 图片关键词搜索（中文/日文/英文均可），对插画、壁纸与海外站点覆盖较好。"
    homepage = "https://yandex.ru/images/"
    search_modes = ("keyword",)

    def search(self, ctx: SearchContext) -> list[Candidate]:
        out: list[Candidate] = []
        seen: set[str] = set()
        for q in ctx.current_queries():
            if not ctx.check_budget() or len(out) >= ctx.max_results:
                break
            for page in range(ctx.max_pages):
                if not ctx.check_budget() or len(out) >= ctx.max_results:
                    break
                try:
                    text = ctx.http.get_text(
                        "https://yandex.ru/images/search",
                        params={"text": q, "p": page},
                        headers={"Referer": "https://yandex.ru/images/"},
                    )
                except Exception as exc:
                    ctx.warning(f"[Yandex 图片] 请求失败: {exc}", query=q, page=page)
                    break
                items = parse_yandex_html(text)
                if not items:
                    break
                for it in items:
                    orig = it["orig"]
                    if orig in seen:
                        continue
                    seen.add(orig)
                    page_url = it["page"] or f"https://yandex.ru/images/search?text={quote(q)}"
                    out.append(Candidate(
                        platform="yandex_images",
                        kind="image",
                        title=it["title"],
                        page_url=page_url,
                        image_url=orig,
                        thumb_url=it["thumb"],
                        query=q,
                        source="yandex_images",
                        extra={"domain": it["domain"], "referer": "https://yandex.ru/"},
                    ))
                    if len(out) >= ctx.max_results:
                        break
        return out


# --------------------------------------------------------------------------- Duitang
class DuitangAdapter(BaseAdapter):
    id = "duitang"
    name = "堆糖"
    category = "social"
    kinds = ("image",)
    default_enabled = True
    description = "堆糖图片/专辑搜索 API；头像合集、日系插画搬运多，支持命中后回查作者与专辑详情。"
    homepage = "https://www.duitang.com/"
    search_modes = ("keyword",)

    def search(self, ctx: SearchContext) -> list[Candidate]:
        out: list[Candidate] = []
        seen: set[str] = set()
        headers = {"Referer": "https://www.duitang.com/"}
        queries = ctx.current_queries()
        per_query = max(15, ctx.max_results // max(1, min(len(queries), 4)))
        for q in queries:
            if not ctx.check_budget() or len(out) >= ctx.max_results:
                break
            q_before = len(out)
            for page in range(ctx.max_pages):
                if not ctx.check_budget() or len(out) >= ctx.max_results or len(out) - q_before >= per_query:
                    break
                start = page * 100
                try:
                    data = ctx.http.get_json(
                        "https://www.duitang.com/napi/blog/list/by_search/",
                        params={"kw": q, "start": start, "limit": 100},
                        headers=headers,
                    )
                except Exception as exc:
                    ctx.warning(f"[堆糖] 搜索失败: {exc}", query=q, page=page)
                    break
                objs = ((data or {}).get("data") or {}).get("object_list") or []
                if not objs:
                    break
                rank_base = page * 100
                for oi, o in enumerate(objs):
                    if not isinstance(o, dict):
                        continue
                    photo = o.get("photo") or {}
                    path = photo.get("path") or ""
                    if not path:
                        continue
                    bid = str(o.get("id", ""))
                    key = f"{bid}:{path}"
                    if key in seen:
                        continue
                    seen.add(key)
                    out.append(Candidate(
                        platform="duitang",
                        kind="image",
                        title=_clean_text(o.get("msg") or ""),
                        page_url=f"https://www.duitang.com/blog/?id={bid}",
                        image_url=path,
                        thumb_url=path,
                        author=str(o.get("sender_id") or o.get("sender") or ""),
                        published_at=str(o.get("add_datetime") or ""),
                        query=q,
                        source="duitang",
                        external_id=bid,
                        extra={
                            "photo_id": photo.get("id"),
                            "album_id": o.get("atlas_id"),
                            "width": photo.get("width"),
                            "height": photo.get("height"),
                            "referer": "https://www.duitang.com/",
                            "search_rank": rank_base + oi + 1,
                        },
                    ))
                    if len(out) >= ctx.max_results or len(out) - q_before >= per_query:
                        break
        return out

    def enrich_candidate(self, cand: Candidate, ctx: SearchContext) -> Candidate:
        if not cand.external_id:
            return cand
        try:
            data = ctx.http.get_json(
                "https://www.duitang.com/napi/blog/detail/",
                params={"blog_id": cand.external_id},
                headers={"Referer": cand.page_url or "https://www.duitang.com/"},
            )
        except Exception:
            return cand
        d = (data or {}).get("data") or {}
        blog = d.get("blog") or d.get("object") or d
        sender = d.get("sender") or blog.get("sender") or {}
        photo = d.get("photo") or blog.get("photo") or {}
        username = sender.get("username") or sender.get("nickname") or ""
        if username:
            cand.author = str(username)
        msg = blog.get("msg") or blog.get("content") or ""
        if msg and not cand.title:
            cand.title = _clean_text(msg)
        add_time = (
            blog.get("add_datetime") or blog.get("add_time")
            or blog.get("oriAddDatetime") or d.get("oriAddDatetime") or ""
        )
        if add_time:
            cand.published_at = str(add_time)
        if isinstance(photo, dict):
            for k in ("path", "width", "height", "id"):
                if photo.get(k) is not None:
                    cand.extra[f"photo_{k}"] = photo.get(k)
        if d.get("atlas") or blog.get("atlas"):
            atlas = d.get("atlas") or blog.get("atlas") or {}
            cand.extra["album_name"] = atlas.get("name") or atlas.get("title") or ""
            cand.extra["album_desc"] = atlas.get("desc") or ""
            cand.extra["album_count"] = atlas.get("count")
        cand.extra["detail_enriched"] = True
        return cand


# --------------------------------------------------------------------------- Huaban
class HuabanAdapter(BaseAdapter):
    id = "huaban"
    name = "花瓣"
    category = "social"
    kinds = ("image",)
    default_enabled = True
    description = "花瓣网图片搜索 API，设计/插画/头像采集集中，无需登录。"
    homepage = "https://huaban.com/"
    search_modes = ("keyword",)

    def search(self, ctx: SearchContext) -> list[Candidate]:
        out: list[Candidate] = []
        seen: set[str] = set()
        headers = {"Referer": "https://huaban.com/"}
        for q in ctx.current_queries():
            if not ctx.check_budget() or len(out) >= ctx.max_results:
                break
            for page in range(1, ctx.max_pages + 1):
                if not ctx.check_budget() or len(out) >= ctx.max_results:
                    break
                try:
                    data = ctx.http.get_json(
                        "https://api.huaban.com/search/file",
                        params={"text": q, "limit": 20, "page": page},
                        headers=headers,
                    )
                except Exception as exc:
                    ctx.warning(f"[花瓣] 搜索失败: {exc}", query=q, page=page)
                    break
                pins = (data or {}).get("pins") or []
                if not pins:
                    break
                for p in pins:
                    if not isinstance(p, dict):
                        continue
                    f = p.get("file") or {}
                    img = f.get("url") or ""
                    if not img and f.get("key"):
                        img = f"https://hbimg.huabanimg.com/{f['key']}_fw658"
                    if not img:
                        continue
                    pid = p.get("pin_id") or p.get("id")
                    page_url = f"https://huaban.com/pins/{pid}"
                    if page_url in seen:
                        continue
                    seen.add(page_url)
                    board = p.get("board") or {}
                    user = p.get("user") or {}
                    out.append(Candidate(
                        platform="huaban",
                        kind="image",
                        title=_clean_text(p.get("raw_text") or board.get("title") or ""),
                        page_url=page_url,
                        image_url=img,
                        thumb_url=img,
                        author=str(user.get("username") or user.get("nickname") or ""),
                        query=q,
                        source="huaban",
                        external_id=str(pid or ""),
                        extra={"width": f.get("width"), "height": f.get("height"), "board": board.get("title"),
                               "referer": "https://huaban.com/"},
                    ))
                    if len(out) >= ctx.max_results:
                        break
        return out


# --------------------------------------------------------------------------- Weibo
class WeiboAdapter(BaseAdapter):
    id = "weibo"
    name = "微博"
    category = "social"
    kinds = ("image", "video")
    needs_auth = False
    default_enabled = True
    description = "微博移动端搜索接口，抓取图文配图与视频封面/直链；配置微博 Cookie 可提升搜索成功率。"
    homepage = "https://m.weibo.cn/"
    search_modes = ("keyword",)
    cookie_setting = "weibo_cookie"

    def search(self, ctx: SearchContext) -> list[Candidate]:
        out: list[Candidate] = []
        seen: set[str] = set()
        cookie = ctx.cookie("weibo_cookie")
        headers = {"Referer": "https://m.weibo.cn/", "X-Requested-With": "XMLHttpRequest"}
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
                        "https://m.weibo.cn/api/container/getIndex",
                        params={"containerid": f"100103type=1&q={q}", "page_type": "searchall", "page": page},
                        headers=headers,
                    )
                except Exception as exc:
                    ctx.warning(f"[微博] 搜索失败: {exc}", query=q, page=page)
                    break
                cards = (data or {}).get("data", {}).get("cards") or []
                found_any = False
                for card in cards:
                    if not isinstance(card, dict):
                        continue
                    mblogs = _collect_mblogs(card)
                    for mb in mblogs:
                        found_any = True
                        mid = str(mb.get("id") or mb.get("mid") or "")
                        if not mid:
                            continue
                        page_url = f"https://m.weibo.cn/detail/{mid}"
                        title = _clean_text(mb.get("text_raw") or mb.get("text") or "")
                        user = mb.get("user") or {}
                        author = str(user.get("screen_name") or "")
                        created = str(mb.get("created_at") or "")
                        base = dict(platform="weibo", title=title, page_url=page_url, author=author,
                                    published_at=created, query=q, source="weibo", external_id=mid,
                                    extra={"referer": "https://weibo.com/", "mid": mid})
                        pics = mb.get("pics") or []
                        pic_urls: list[str] = []
                        for pic in pics:
                            if not isinstance(pic, dict):
                                continue
                            u = ((pic.get("large") or {}).get("url") or pic.get("url") or "")
                            if u:
                                pic_urls.append(u.replace("http://", "https://"))
                        if not pic_urls:
                            for pid in (mb.get("pic_ids") or []):
                                pic_urls.append(f"https://wx1.sinaimg.cn/orj480/{pid}.jpg")
                        for idx, u in enumerate(pic_urls):
                            if u in seen:
                                continue
                            seen.add(u)
                            out.append(Candidate(kind="image", image_url=u, thumb_url=u, **base))
                            if len(out) >= ctx.max_results:
                                break
                        page_info = mb.get("page_info") or {}
                        if page_info.get("type") == "video":
                            media = page_info.get("media_info") or {}
                            video_url = (
                                media.get("stream_url_hd") or media.get("stream_url") or
                                media.get("mp4_720p_mp4") or media.get("mp4_hd_url") or
                                media.get("h5_url") or ""
                            )
                            cover = ((page_info.get("page_pic") or {}).get("url") or "")
                            vkey = f"{page_url}:video"
                            if vkey not in seen:
                                seen.add(vkey)
                                out.append(Candidate(
                                    **{**base, "platform": "weibo", "title": title or _clean_text(page_info.get("title") or "")},
                                    kind="video", image_url=cover, video_url=video_url,
                                ))
                        if len(out) >= ctx.max_results:
                            break
                    if len(out) >= ctx.max_results:
                        break
                if not found_any or len(out) >= ctx.max_results:
                    break
        return out


def _collect_mblogs(obj: Any, depth: int = 0) -> list[dict]:
    if depth > 6:
        return []
    found: list[dict] = []
    if isinstance(obj, dict):
        if isinstance(obj.get("mblog"), dict):
            found.append(obj["mblog"])
        for v in obj.values():
            if isinstance(v, (dict, list)):
                found.extend(_collect_mblogs(v, depth + 1))
    elif isinstance(obj, list):
        for v in obj:
            if isinstance(v, (dict, list)):
                found.extend(_collect_mblogs(v, depth + 1))
    return found


# --------------------------------------------------------------------------- Bilibili
def parse_bilibili_search_html(text: str, limit: int = 80) -> list[dict]:
    """Parse search page (window.__pinia) for BV ids, titles and durations."""
    i = text.find("window.__pinia=")
    section = text[i:] if i >= 0 else text
    end = section.find("</script>")
    if end > 0:
        section = section[:end]
    matches = list(re.finditer(r'"(BV[0-9A-Za-z]{10})"', section))
    out: list[dict] = []
    seen: set[str] = set()
    for idx, m in enumerate(matches):
        bv = m.group(1)
        if bv in seen:
            continue
        seen.add(bv)
        start = m.end()
        stop = matches[idx + 1].start() if idx + 1 < len(matches) else min(len(section), start + 900)
        seg = section[start:min(stop, start + 900)]
        title = ""
        tm = re.search(r'"title":"((?:[^"\\]|\\.)*)"', seg)
        if tm:
            try:
                title = json.loads('"' + tm.group(1) + '"')
            except Exception:
                title = tm.group(1)
        if not title:
            tokens = re.findall(r'"((?:[^"\\]|\\.)*)"', seg)
            for tok in tokens[:8]:
                if "em class" in tok or re.search(r"[\u4e00-\u9fff]", tok):
                    title = tok
                    break
        title = _clean_text(title)
        dur = 0
        dm = re.search(r'"(\d{1,2}:\d{2})"', seg)
        if dm:
            parts = [int(x) for x in dm.group(1).split(":")]
            dur = parts[0] * 60 + parts[1] if len(parts) == 2 else 0
        out.append({"bvid": bv, "title": title, "duration": dur})
        if len(out) >= limit:
            break
    return out


class BilibiliAdapter(BaseAdapter):
    id = "bilibili"
    name = "哔哩哔哩"
    category = "video"
    kinds = ("video",)
    needs_auth = False
    default_enabled = True
    description = ("B站 JSON 搜索 API（自动带首页 Cookie，避免 412），返回标题/作者/封面/时长；"
                   "长视频先用官方 storyboard 预览图筛出最可能的时间窗，再通过 ffmpeg 远程抽帧 ≥5fps 逐帧比对，"
                   "支持 4 小时以上长视频而无需下载整片。")
    homepage = "https://www.bilibili.com/"
    search_modes = ("keyword", "video_scan", "storyboard_prefilter")
    cookie_setting = "bilibili_cookie"
    UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
          "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36")

    def _headers(self, ctx: SearchContext) -> dict:
        cookie = ctx.cookie("bilibili_cookie").strip()
        if not cookie:
            try:
                cookie = "; ".join(f"{c.name}={c.value}" for c in ctx.http.client.cookies.jar)
            except Exception:
                cookie = ""
        h = {
            "User-Agent": (ctx.settings.get("user_agent") or self.UA),
            "Referer": "https://www.bilibili.com/",
            "Origin": "https://www.bilibili.com",
            "Accept": "application/json, text/plain, */*",
            "Accept-Language": "zh-CN,zh;q=0.9",
        }
        if cookie:
            h["Cookie"] = cookie
        return h

    @staticmethod
    def _parse_duration(value: Any) -> int:
        if isinstance(value, (int, float)):
            return int(value)
        s = str(value or "").strip()
        if not s:
            return 0
        if s.isdigit():
            return int(s)
        parts = s.split(":")
        try:
            nums = [int(x) for x in parts]
        except Exception:
            return 0
        if len(nums) == 2:
            return nums[0] * 60 + nums[1]
        if len(nums) == 3:
            return nums[0] * 3600 + nums[1] * 60 + nums[2]
        return 0

    def search(self, ctx: SearchContext) -> list[Candidate]:
        out: list[Candidate] = []
        seen: set[str] = set()
        headers = self._headers(ctx)
        from ..media import format_tc  # local import to avoid adapter import cycles
        # Warm up cookies on homepage first; API returns HTTP 412 without buvid3/b_nut.
        try:
            ctx.http.request("GET", self.homepage, headers={"User-Agent": headers["User-Agent"]}, retries=1)
            headers = self._headers(ctx)
        except Exception as exc:
            ctx.warning(f"[B站] 首页 Cookie 预热失败（仍尝试 API）: {type(exc).__name__}")
        used_queries = 0
        for q in ctx.current_queries():
            if not ctx.check_budget() or len(out) >= ctx.max_results or used_queries >= ctx.max_queries:
                break
            used_queries += 1
            q_count = 0
            for page in range(1, ctx.max_pages + 1):
                if not ctx.check_budget() or len(out) >= ctx.max_results:
                    break
                try:
                    data = ctx.http.get_json(
                        "https://api.bilibili.com/x/web-interface/search/type",
                        params={"search_type": "video", "keyword": q, "page": page},
                        headers=headers, referer="https://search.bilibili.com/", retries=2,
                    )
                except Exception as exc:
                    ctx.warning(f"[B站] 搜索失败: {type(exc).__name__}: {str(exc)[:100]}", query=q, page=page)
                    break
                if not isinstance(data, dict) or data.get("code") != 0:
                    ctx.warning(f"[B站] 搜索返回异常 code={(data or {}).get('code')} msg={(data or {}).get('message')}",
                                query=q, page=page)
                    break
                arr = ((data.get("data") or {}).get("result") or [])
                if not arr:
                    break
                latin_only = bool(re.fullmatch(r"[A-Za-z][A-Za-z0-9_\-]{2,24}", q.strip()))
                for rank, it in enumerate(arr):
                    if not isinstance(it, dict):
                        continue
                    bv = str(it.get("bvid") or "").strip()
                    if not bv or bv in seen:
                        continue
                    seen.add(bv)
                    pic = str(it.get("pic") or "").replace("\\/", "/")
                    if pic.startswith("//"):
                        pic = "https:" + pic
                    dur = self._parse_duration(it.get("duration"))
                    title = _clean_text(it.get("title") or "")
                    author = _clean_text(it.get("author") or "")
                    desc = _clean_text(it.get("description") or "", 200)
                    ql = q.strip().lower()
                    hint = 0.0
                    if ql and ql == author.lower():
                        hint = 0.95
                    elif ql and ql in author.lower():
                        hint = 0.85
                    elif ql and ql in title.lower():
                        hint = 0.70
                    # For a single Latin token (uploader/watermark OCR), drop unrelated search noise.
                    if latin_only and hint < 0.5:
                        hay = f"{title} {author} {desc}".lower()
                        if ql not in hay:
                            continue
                    q_count += 1
                    out.append(Candidate(
                        platform="bilibili",
                        kind="video",
                        title=title,
                        page_url=f"https://www.bilibili.com/video/{bv}",
                        image_url=pic,
                        author=author,
                        published_at=str(it.get("pubdate") or ""),
                        query=q,
                        source=f"bilibili:search:{q}",
                        external_id=bv,
                        thumb_url=pic,
                        similarity_hint=hint,
                        extra={
                            "bvid": bv, "duration": dur, "duration_text": str(it.get("duration") or ""),
                            "search_rank": rank + 1, "referer": "https://www.bilibili.com/",
                            "cover": pic, "description": _clean_text(it.get("description") or "", 200),
                        },
                    ))
                    if len(out) >= ctx.max_results:
                        break
                if len(arr) < 20 or len(out) >= ctx.max_results:
                    break
            ctx.info(f"[B站] 检索词「{q}」→ {q_count} 条视频候选")
        return out

    def prepare_video(self, cand: Candidate, ctx: SearchContext) -> Optional[tuple[str, dict]]:
        bv = cand.external_id or cand.extra.get("bvid")
        if not bv:
            return None
        headers = self._headers(ctx)
        try:
            cid = cand.extra.get("cid")
            if not cid:
                view = ctx.http.get_json(
                    "https://api.bilibili.com/x/web-interface/view",
                    params={"bvid": bv}, headers=headers, referer="https://www.bilibili.com/",
                )
                if not view or view.get("code") != 0:
                    raise AdapterError(f"view API 返回 code={view.get('code') if view else None}")
                data = view.get("data") or {}
                cid = data.get("cid")
                cand.extra["cid"] = cid
                dur = data.get("duration")
                if not cand.title and data.get("title"):
                    cand.title = data["title"]
                if dur:
                    cand.extra["duration"] = int(dur)
            play = ctx.http.get_json(
                "https://api.bilibili.com/x/player/playurl",
                params={"bvid": bv, "cid": cid, "qn": 16, "fnval": 0, "platform": "html5"},
                headers=headers, referer="https://www.bilibili.com/",
            )
            durl = ((play or {}).get("data") or {}).get("durl") or []
            if not durl:
                raise AdapterError(f"playurl 未返回直链 code={play.get('code') if play else None}")
            return durl[0].get("url"), dict(headers)
        except Exception as exc:
            ctx.warning(f"[B站] 解析视频直链失败 {bv}: {exc}")
            return None

    def suggest_scan_windows(self, cand: Candidate, ctx: SearchContext, target: Any,
                             limit: int = 5, half_span: float = 15.0) -> list[tuple[float, float]]:
        """Use Bilibili's official video storyboard (one preview frame / ~6s) to pick
        windows most likely to contain the target, so multi-hour videos can be scanned cheaply.
        """
        from ..media import format_tc
        bv = cand.external_id or cand.extra.get("bvid")
        if not bv:
            return []
        headers = self._headers(ctx)
        try:
            view = ctx.http.get_json(
                "https://api.bilibili.com/x/web-interface/view",
                params={"bvid": bv}, headers=headers, referer="https://www.bilibili.com/",
            )
            if not view or view.get("code") != 0:
                return []
            vd = view.get("data") or {}
            cid = vd.get("cid")
            duration = float(vd.get("duration") or cand.extra.get("duration") or 0)
            if not cid or duration <= 0:
                return []
            cand.extra["cid"] = cid
            cand.extra["duration"] = int(duration)
            shot = ctx.http.get_json(
                "https://api.bilibili.com/x/player/videoshot",
                params={"bvid": bv, "cid": cid, "index": 1},
                headers=headers, referer="https://www.bilibili.com/", retries=1,
            )
            sd = (shot or {}).get("data") or {}
            images = sd.get("image") or []
            index = sd.get("index") or []
            x_len = int(sd.get("img_x_len") or 10)
            y_len = int(sd.get("img_y_len") or 10)
            x_size = int(sd.get("img_x_size") or 480)
            y_size = int(sd.get("img_y_size") or 270)
            if not images:
                return []
            # Cap network work; 24 sheets * 100 cells covers ~4h.
            images = images[:30]
            downloaded: dict[int, bytes] = {}

            def fetch(i_url: tuple[int, str]) -> None:
                idx, u = i_url
                if u.startswith("//"):
                    u = "https:" + u
                try:
                    downloaded[idx] = ctx.http.download_bytes(
                        u, max_mb=8, headers={"User-Agent": headers["User-Agent"],
                                              "Referer": "https://www.bilibili.com/"},
                        timeout=25, referer="https://www.bilibili.com/", retries=1,
                    )
                except Exception:
                    pass

            from concurrent.futures import ThreadPoolExecutor
            with ThreadPoolExecutor(max_workers=4) as pool:
                list(pool.map(fetch, list(enumerate(images))))
            if not downloaded:
                return []
            cells_per_sheet = max(1, x_len * y_len)
            total_cells = len(images) * cells_per_sheet
            scored: list[tuple[float, float]] = []
            for si in sorted(downloaded):
                try:
                    arr = np.frombuffer(downloaded[si], dtype=np.uint8)
                    sheet = cv2.imdecode(arr, cv2.IMREAD_COLOR)
                except Exception:
                    continue
                if sheet is None:
                    continue
                sh, sw = sheet.shape[:2]
                cw = min(x_size, sw // x_len) if x_len else x_size
                ch = min(y_size, sh // y_len) if y_len else y_size
                for r in range(y_len):
                    for c in range(x_len):
                        k = si * cells_per_sheet + r * x_len + c
                        if k >= total_cells:
                            break
                        cell = sheet[r * ch:(r + 1) * ch, c * cw:(c + 1) * cw]
                        if cell.size == 0:
                            continue
                        try:
                            sc = target.coarse_frame_score(cell)
                        except Exception:
                            sc = 0.0
                        if sc <= 0.16:
                            continue
                        if k < len(index):
                            t = float(index[k])
                        else:
                            t = duration * k / float(total_cells)
                        if t < 0 or t > duration:
                            continue
                        scored.append((float(sc), t))
            if not scored:
                ctx.info(f"[B站] storyboard 预览图未找到相似场景（{bv}）")
                return []
            scored.sort(key=lambda x: -x[0])
            picked: list[tuple[float, float]] = []
            for sc, t in scored:
                if any(abs(t - pt) < half_span * 1.1 for _, pt in picked):
                    continue
                picked.append((sc, t))
                if len(picked) >= max(1, int(limit)):
                    break
            windows = sorted((max(0.0, t - half_span), min(duration, t + half_span)) for _, t in picked)
            ctx.info(
                f"[B站] storyboard 预筛 {len(scored)} 帧，选中 {len(picked)} 个时间窗："
                + "、".join(f"{format_tc(a)}-{format_tc(b)}" for a, b in windows)
                + f"（最高粗分 {picked[0][0]:.3f}）"
            )
            return windows
        except Exception as exc:
            ctx.warning(f"[B站] storyboard 预筛失败 {bv}: {type(exc).__name__}: {str(exc)[:120]}")
            return []
