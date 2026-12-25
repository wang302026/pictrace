"""Booru / anime art gallery adapters: yande.re, Konachan, Danbooru, Gelbooru, Safebooru, Zerochan, e-shuushuu."""
from __future__ import annotations

import re
from typing import Any
from urllib.parse import quote

from .base import BaseAdapter, Candidate, SearchContext


def _tag_queries(ctx: SearchContext) -> list[str]:
    tags = [t.strip() for t in (ctx.booru_tags or []) if t and t.strip()]
    if tags:
        return tags[: ctx.max_queries]
    # fall back to English-only queries
    return [q for q in ctx.current_queries() if all(ord(c) < 128 for c in q)][:3]


class _JsonBooruAdapter(BaseAdapter):
    category = "booru"
    kinds = ("image",)
    default_enabled = False
    api_url = ""
    page_url_tpl = ""
    object_key = "list"
    description = ""
    homepage = ""

    def _parse(self, data: Any) -> list[dict]:
        if isinstance(data, list):
            return [x for x in data if isinstance(x, dict)]
        if isinstance(data, dict):
            for key in (self.object_key, "post", "posts", "data"):
                val = data.get(key)
                if isinstance(val, list):
                    return [x for x in val if isinstance(x, dict)]
        return []

    def _params(self, tag: str, page: int, ctx: SearchContext) -> dict:
        return {"tags": tag, "limit": 40, "page": page}

    def search(self, ctx: SearchContext) -> list[Candidate]:
        out: list[Candidate] = []
        seen: set[str] = set()
        tags = _tag_queries(ctx)
        if not tags:
            ctx.info(f"[{self.name}] 缺少英文 booru 标签，已跳过（可在任务或设置中填写 booru_tags）")
            return out
        for tag in tags:
            if not ctx.check_budget() or len(out) >= ctx.max_results:
                break
            for page in range(1, ctx.max_pages + 1):
                if not ctx.check_budget() or len(out) >= ctx.max_results:
                    break
                try:
                    data = ctx.http.get_json(
                        self.api_url, params=self._params(tag, page, ctx),
                        headers={"Referer": self.homepage}, referer=self.homepage,
                    )
                except Exception as exc:
                    ctx.warning(f"[{self.name}] 请求失败: {exc}", tag=tag, page=page)
                    break
                posts = self._parse(data)
                if not posts:
                    break
                for p in posts:
                    cand = self._to_candidate(p, tag, ctx)
                    if not cand:
                        continue
                    key = cand.dedupe_key()
                    if key in seen:
                        continue
                    seen.add(key)
                    out.append(cand)
                    if len(out) >= ctx.max_results:
                        break
                if len(posts) < 40 and self.object_key != "posts":
                    # some APIs ignore page or have fewer items; stop only when clearly last
                    if len(posts) < 10:
                        break
        return out

    def _to_candidate(self, p: dict, tag: str, ctx: SearchContext) -> Candidate | None:
        raise NotImplementedError


class YandeReAdapter(_JsonBooruAdapter):
    id = "yande_re"
    name = "yande.re"
    default_enabled = True
    api_url = "https://yande.re/post.json"
    page_url_tpl = "https://yande.re/post/show/{id}"
    description = "yande.re 图库 JSON API，按英文标签检索；帖子含 source 原始来源链接，适合确认动漫插画出处。"
    homepage = "https://yande.re/"

    def _to_candidate(self, p: dict, tag: str, ctx: SearchContext) -> Candidate | None:
        pid = p.get("id")
        img = p.get("file_url") or p.get("sample_url") or p.get("jpeg_url") or ""
        if not pid or not img:
            return None
        return Candidate(
            platform="yande_re", kind="image",
            title=f"post #{pid} · {str(p.get('tags') or '')[:120]}",
            page_url=self.page_url_tpl.format(id=pid), image_url=img,
            thumb_url=p.get("preview_url") or p.get("sample_url") or img,
            author=str(p.get("author") or ""), query=tag, source="yande_re",
            external_id=str(pid),
            extra={"source_url": p.get("source") or "", "rating": p.get("rating") or "",
                   "tags": p.get("tags") or "", "md5": p.get("md5") or "",
                   "width": p.get("width"), "height": p.get("height")},
        )


class KonachanAdapter(_JsonBooruAdapter):
    id = "konachan"
    name = "Konachan"
    default_enabled = True
    api_url = "https://konachan.com/post.json"
    page_url_tpl = "https://konachan.com/post/show/{id}"
    description = "Konachan 动漫壁纸/插画图库 API，按英文标签检索。"
    homepage = "https://konachan.com/"

    def _to_candidate(self, p: dict, tag: str, ctx: SearchContext) -> Candidate | None:
        pid = p.get("id")
        img = p.get("file_url") or p.get("sample_url") or p.get("jpeg_url") or ""
        if not pid or not img:
            return None
        return Candidate(
            platform="konachan", kind="image",
            title=f"post #{pid} · {str(p.get('tags') or '')[:120]}",
            page_url=self.page_url_tpl.format(id=pid), image_url=img,
            thumb_url=p.get("preview_url") or p.get("sample_url") or img,
            author=str(p.get("author") or ""), query=tag, source="konachan", external_id=str(pid),
            extra={"source_url": p.get("source") or "", "rating": p.get("rating") or "",
                   "tags": p.get("tags") or "", "width": p.get("width"), "height": p.get("height")},
        )


class DanbooruAdapter(_JsonBooruAdapter):
    id = "danbooru"
    name = "Danbooru"
    default_enabled = True
    api_url = "https://danbooru.donmai.us/posts.json"
    page_url_tpl = "https://danbooru.donmai.us/posts/{id}"
    description = "Danbooru 动漫图库 API，标注画师/角色标签与 source 原出处，适合二次元插画溯源。"
    homepage = "https://danbooru.donmai.us/"

    def _params(self, tag: str, page: int, ctx: SearchContext) -> dict:
        return {"tags": tag, "limit": 40, "page": page}

    def _to_candidate(self, p: dict, tag: str, ctx: SearchContext) -> Candidate | None:
        pid = p.get("id")
        img = p.get("file_url") or p.get("large_file_url") or p.get("preview_file_url") or ""
        if not pid or not img:
            return None
        artist = p.get("tag_string_artist") or p.get("tag_string_character") or ""
        return Candidate(
            platform="danbooru", kind="image",
            title=f"post #{pid} · {str(p.get('tag_string_general') or '')[:120]}",
            page_url=self.page_url_tpl.format(id=pid), image_url=img,
            thumb_url=p.get("preview_file_url") or img,
            author=str(artist), query=tag, source="danbooru", external_id=str(pid),
            extra={"source_url": p.get("source") or "", "rating": p.get("rating") or "",
                   "artist_tags": artist, "pixiv_id": p.get("pixiv_id"),
                   "md5": p.get("md5") or "", "width": p.get("image_width"), "height": p.get("image_height")},
        )


class GelbooruAdapter(_JsonBooruAdapter):
    id = "gelbooru"
    name = "Gelbooru"
    default_enabled = True
    api_url = "https://gelbooru.com/index.php"
    page_url_tpl = "https://gelbooru.com/index.php?page=post&s=view&id={id}"
    object_key = "post"
    description = "Gelbooru 图库 API（匿名可搜；若受限可在设置填写 gelbooru_api_key / user_id）。"
    homepage = "https://gelbooru.com/"

    def _params(self, tag: str, page: int, ctx: SearchContext) -> dict:
        params = {"page": "dapi", "s": "post", "q": "index", "json": 1, "tags": tag, "limit": 40, "pid": page - 1}
        api_key = ctx.settings.get("gelbooru_api_key") or ""
        user_id = ctx.settings.get("gelbooru_user_id") or ""
        if api_key and user_id:
            params.update({"api_key": api_key, "user_id": user_id})
        return params

    def _to_candidate(self, p: dict, tag: str, ctx: SearchContext) -> Candidate | None:
        pid = p.get("id")
        img = p.get("file_url") or p.get("sample_url") or p.get("preview_url") or ""
        if not pid or not img:
            return None
        return Candidate(
            platform="gelbooru", kind="image",
            title=f"post #{pid} · {str(p.get('tags') or '')[:120]}",
            page_url=self.page_url_tpl.format(id=pid), image_url=img,
            thumb_url=p.get("preview_url") or img,
            author=str(p.get("owner") or ""), query=tag, source="gelbooru", external_id=str(pid),
            extra={"source_url": p.get("source") or "", "rating": p.get("rating") or "",
                   "tags": p.get("tags") or "", "width": p.get("width"), "height": p.get("height")},
        )


class SafebooruAdapter(_JsonBooruAdapter):
    id = "safebooru"
    default_enabled = True
    name = "Safebooru"
    api_url = "https://safebooru.org/index.php"
    page_url_tpl = "https://safebooru.org/index.php?page=post&s=view&id={id}"
    object_key = "post"
    description = "Safebooru 全年龄向动漫图库 API。"
    homepage = "https://safebooru.org/"

    def _params(self, tag: str, page: int, ctx: SearchContext) -> dict:
        return {"page": "dapi", "s": "post", "q": "index", "json": 1, "tags": tag, "limit": 40, "pid": page - 1}

    def _to_candidate(self, p: dict, tag: str, ctx: SearchContext) -> Candidate | None:
        pid = p.get("id")
        img = p.get("image") or p.get("file_url") or p.get("sample_url") or ""
        if isinstance(img, str) and img and not img.startswith("http"):
            img = "https://safebooru.org/images/" + img
        if not pid or not img:
            return None
        return Candidate(
            platform="safebooru", kind="image",
            title=f"post #{pid} · {str(p.get('tags') or '')[:120]}",
            page_url=self.page_url_tpl.format(id=pid), image_url=img,
            thumb_url=p.get("preview_url") or img,
            author=str(p.get("owner") or ""), query=tag, source="safebooru", external_id=str(pid),
            extra={"source_url": p.get("source") or "", "rating": p.get("rating") or "",
                   "tags": p.get("tags") or "", "width": p.get("width"), "height": p.get("height")},
        )


class ZerochanAdapter(BaseAdapter):
    id = "zerochan"
    name = "Zerochan"
    category = "booru"
    kinds = ("image",)
    default_enabled = True
    description = "Zerochan 动漫图片搜索页；使用英文标签（来自 booru_tags）检索并抓取缩略图精扫。"
    homepage = "https://www.zerochan.net/"

    def search(self, ctx: SearchContext) -> list[Candidate]:
        out: list[Candidate] = []
        seen: set[str] = set()
        terms = _tag_queries(ctx)
        if not terms:
            ctx.info("[Zerochan] 缺少英文标签，已跳过")
            return out
        headers = {"Referer": "https://www.zerochan.net/"}
        for term in terms:
            if not ctx.check_budget() or len(out) >= ctx.max_results:
                break
            q = term.replace("_", " ")
            for page in range(1, ctx.max_pages + 1):
                if not ctx.check_budget() or len(out) >= ctx.max_results:
                    break
                try:
                    html_text = ctx.http.get_text(
                        "https://www.zerochan.net/search",
                        params={"q": q, **({"p": page} if page > 1 else {})}, headers=headers,
                    )
                except Exception as exc:
                    ctx.warning(f"[Zerochan] 请求失败: {exc}", term=term)
                    break
                found = 0
                for m in re.finditer(r'data-id="(\d+)"[^>]*>(.*?)</li>', html_text, re.S):
                    pid, block = m.group(1), m.group(2)
                    if pid in seen:
                        continue
                    tm = re.search(r'(https://s\d\.zerochan\.net/240/[^"\s]+\.(?:avif|jpg|jpeg|png|webp))', block)
                    if not tm:
                        continue
                    thumb = tm.group(1).replace(".avif", ".jpg")
                    alt = re.search(r'alt="([^"]*)"', block)
                    seen.add(pid)
                    found += 1
                    out.append(Candidate(
                        platform="zerochan", kind="image",
                        title=(alt.group(1) if alt else f"Zerochan #{pid}")[:300],
                        page_url=f"https://www.zerochan.net/{pid}",
                        image_url=thumb, thumb_url=thumb, query=term, source="zerochan", external_id=pid,
                        extra={"referer": "https://www.zerochan.net/"},
                    ))
                    if len(out) >= ctx.max_results:
                        break
                if found == 0:
                    break
        return out


class EshuushuuAdapter(BaseAdapter):
    id = "eshuushuu"
    name = "e-shuushuu"
    category = "booru"
    kinds = ("image",)
    default_enabled = True
    description = "e-shuushuu 动漫插画图库搜索（英文标签/关键词），页面结构较老但无需登录。"
    homepage = "https://e-shuushuu.net/"

    def search(self, ctx: SearchContext) -> list[Candidate]:
        out: list[Candidate] = []
        seen: set[str] = set()
        terms = _tag_queries(ctx)
        headers = {"Referer": "https://e-shuushuu.net/"}
        for term in terms:
            if not ctx.check_budget() or len(out) >= ctx.max_results:
                break
            q = term.replace("_", " ")
            for page in range(1, ctx.max_pages + 1):
                if not ctx.check_budget() or len(out) >= ctx.max_results:
                    break
                try:
                    html_text = ctx.http.get_text(
                        "https://e-shuushuu.net/search/results/",
                        params={"tags": q, **({"page": page} if page > 1 else {})}, headers=headers,
                    )
                except Exception as exc:
                    ctx.warning(f"[e-shuushuu] 请求失败: {exc}")
                    break
                found = 0
                for m in re.finditer(r'href="(?:https?://e-shuushuu\.net)?/image/(\d+)/?"[^>]*>(.{0,600}?)</a>', html_text, re.S):
                    pid, seg = m.group(1), m.group(2)
                    if pid in seen:
                        continue
                    im = re.search(r'<img[^>]+src="([^"]+)"', seg)
                    if not im:
                        continue
                    img = im.group(1)
                    if img.startswith("/"):
                        img = "https://e-shuushuu.net" + img
                    if not img.startswith("http"):
                        continue
                    seen.add(pid)
                    found += 1
                    out.append(Candidate(
                        platform="eshuushuu", kind="image", title=f"e-shuushuu #{pid}",
                        page_url=f"https://e-shuushuu.net/image/{pid}/",
                        image_url=img, thumb_url=img, query=term, source="eshuushuu", external_id=pid,
                        extra={"referer": "https://e-shuushuu.net/"},
                    ))
                    if len(out) >= ctx.max_results:
                        break
                if found == 0:
                    break
        return out