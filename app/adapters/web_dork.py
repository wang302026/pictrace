"""Bing RSS site-dork adapter + generic page/fxtwitter media extraction.

Extends coverage to Zhihu, Tieba, Lofter, Pinterest, Twitter/X, Reddit and any
custom site list configured in settings. Also resolves X/Twitter status links
through the public fxtwitter API when available.
"""
from __future__ import annotations

import json
import re
from typing import Any, Optional
from urllib.parse import urljoin, urlparse

from bs4 import BeautifulSoup

from .base import BaseAdapter, Candidate, SearchContext
from .bing_util import bing_rss_search, parse_bing_rss
from .util import clean_text

SITE_PLATFORM = [
    ("zhihu.com", "zhihu"),
    ("tieba.baidu.com", "tieba"),
    ("lofter.com", "lofter"),
    ("pinterest.", "pinterest"),
    ("x.com", "twitter"),
    ("twitter.com", "twitter"),
    ("reddit.com", "reddit"),
    ("pixiv.net", "pixiv"),
    ("weibo.com", "weibo"),
    ("weibo.cn", "weibo"),
    ("douyin.com", "douyin"),
    ("xiaohongshu.com", "xiaohongshu"),
    ("bilibili.com", "bilibili"),
]


def _platform_for_url(url: str) -> str:
    host = (urlparse(url).hostname or "").lower()
    for key, pid in SITE_PLATFORM:
        if key in host:
            return pid
    return "web"


def _abs_url(base: str, url: str) -> str:
    if not url:
        return ""
    u = url.strip()
    if u.startswith("//"):
        return "https:" + u
    return urljoin(base, u)


def extract_og_images(html_text: str, page_url: str) -> dict:
    """Extract title, author and candidate image URLs from arbitrary HTML."""
    result: dict = {"title": "", "author": "", "images": []}
    if not html_text:
        return result
    soup = BeautifulSoup(html_text, "lxml")
    title = ""
    if soup.title and soup.title.string:
        title = clean_text(soup.title.string, 300)
    author = ""
    metas = soup.find_all("meta")
    for meta in metas:
        key = (meta.get("property") or meta.get("name") or meta.get("itemprop") or "").lower()
        content = (meta.get("content") or "").strip()
        if not content:
            continue
        if key in ("og:title", "twitter:title") and content:
            title = clean_text(content, 300)
        elif key in ("author", "article:author", "og:site_name") and not author:
            author = clean_text(content, 120)
        elif key in ("og:image", "og:image:secure_url", "og:image:url", "twitter:image", "twitter:image:src", "image"):
            result["images"].append(_abs_url(page_url, content))
    for link in soup.find_all("link", rel=True):
        rel = " ".join(link.get("rel") or []).lower()
        if "image_src" in rel and link.get("href"):
            result["images"].append(_abs_url(page_url, link.get("href")))
    # JSON-LD images
    for script in soup.find_all("script", type="application/ld+json"):
        try:
            data = json.loads(script.string or "")
        except Exception:
            continue
        stack = [data]
        while stack:
            node = stack.pop()
            if isinstance(node, dict):
                img = node.get("image")
                if isinstance(img, str):
                    result["images"].append(_abs_url(page_url, img))
                elif isinstance(img, list):
                    for x in img:
                        if isinstance(x, str):
                            result["images"].append(_abs_url(page_url, x))
                        elif isinstance(x, dict) and isinstance(x.get("url"), str):
                            result["images"].append(_abs_url(page_url, x["url"]))
                elif isinstance(img, dict) and isinstance(img.get("url"), str):
                    result["images"].append(_abs_url(page_url, img["url"]))
                for v in node.values():
                    if isinstance(v, (dict, list)):
                        stack.append(v)
            elif isinstance(node, list):
                stack.extend(node)
    # Inline img tags (skip tiny icons/ads)
    bad = re.compile(r"(logo|avatar|icon|sprite|emoji|qrcode|advert|pixel|loading|blank|spacer)", re.I)
    for img in soup.find_all("img")[:60]:
        src = img.get("src") or img.get("data-src") or img.get("data-original") or ""
        if not src or src.startswith("data:"):
            continue
        full = _abs_url(page_url, src)
        if bad.search(full):
            continue
        result["images"].append(full)
    dedup, seen = [], set()
    for u in result["images"]:
        if u and u.startswith(("http://", "https://")) and u not in seen:
            seen.add(u)
            dedup.append(u)
    result["images"] = dedup[:8]
    result["title"] = title
    result["author"] = author
    return result


def parse_fxtwitter(data: Any, fallback_url: str = "", query: str = "") -> list[Candidate]:
    out: list[Candidate] = []
    if not isinstance(data, dict):
        return out
    tweet = data.get("tweet") if isinstance(data.get("tweet"), dict) else data
    author_obj = tweet.get("author") or {}
    author = author_obj.get("name") or ""
    screen = author_obj.get("screen_name") or ""
    text = clean_text(tweet.get("text") or "", 400)
    tid = str(tweet.get("id") or "")
    page_url = fallback_url or (f"https://x.com/{screen}/status/{tid}" if screen and tid else "")
    media = tweet.get("media") or {}
    platform = "twitter"
    for p in (media.get("photos") or []):
        if not isinstance(p, dict):
            continue
        img = p.get("url") or ""
        if not img:
            continue
        out.append(Candidate(
            platform=platform, kind="image", title=text, page_url=page_url,
            image_url=img, thumb_url=img, author=author or screen, published_at=str(tweet.get("created_at") or ""),
            query=query, source="web_dork", external_id=f"x_{tid}_p",
            extra={"referer": "https://x.com/", "headers": {"Referer": "https://x.com/"}},
        ))
    for v in (media.get("videos") or []):
        if not isinstance(v, dict):
            continue
        video_url = v.get("url") or ""
        thumb = v.get("thumbnail_url") or ""
        if not video_url:
            continue
        out.append(Candidate(
            platform=platform, kind="video", title=text, page_url=page_url,
            image_url=thumb, thumb_url=thumb, video_url=video_url, author=author or screen,
            published_at=str(tweet.get("created_at") or ""), query=query, source="web_dork",
            external_id=f"x_{tid}_v",
            extra={"referer": "https://x.com/", "headers": {"Referer": "https://x.com/"}},
        ))
    # external media links in tweet (pbs.twimg.com image URLs)
    for m in re.finditer(r"https?://pbs\.twimg\.com/media/[^\s\"<>]+", text):
        u = m.group(0)
        if u not in [c.image_url for c in out]:
            out.append(Candidate(
                platform=platform, kind="image", title=text, page_url=page_url,
                image_url=u, thumb_url=u, author=author or screen, query=query, source="web_dork",
                extra={"referer": "https://x.com/"},
            ))
    return out


class WebDorkAdapter(BaseAdapter):
    id = "web_dork"
    name = "Bing 站点检索（知乎/贴吧/Lofter/Pinterest/X/Reddit…）"
    category = "dork"
    kinds = ("image", "video")
    default_enabled = True
    description = "用 Bing RSS 做 site: 站点定向发现，抓取页面 og:image/图片及 X/Twitter 媒体；可在设置 dork_sites 里扩展任意站点。"
    homepage = "https://www.bing.com/"
    search_modes = ("keyword", "site_dork", "video_scan")

    def _resolve_x_status(self, ctx: SearchContext, url: str, query: str) -> list[Candidate]:
        m = re.search(r"/status/(\d+)", url)
        if not m:
            return []
        tid = m.group(1)
        try:
            data = ctx.http.get_json(f"https://api.fxtwitter.com/status/{tid}",
                                     headers={"Referer": "https://x.com/"}, timeout=15)
            cands = parse_fxtwitter(data, fallback_url=url, query=query)
            if cands:
                return cands
        except Exception as exc:
            ctx.debug(f"[Bing 站点检索] fxtwitter 失败 {tid}: {exc}")
        return []

    def _resolve_page(self, ctx: SearchContext, url: str, query: str, site_label: str) -> list[Candidate]:
        platform = _platform_for_url(url)
        if platform == "twitter":
            cands = self._resolve_x_status(ctx, url, query)
            if cands:
                return cands
        try:
            resp = ctx.http.request("GET", url, headers={"Referer": f"https://{urlparse(url).hostname}/"},
                                    timeout=15, retries=1)
        except Exception as exc:
            ctx.debug(f"[Bing 站点检索] 页面抓取失败 {url[:80]}: {exc}")
            return []
        ctype = resp.headers.get("content-type", "")
        if ctype.startswith("image/"):
            return [Candidate(
                platform=platform, kind="image", title="direct image", page_url=url, image_url=url,
                thumb_url=url, query=query, source="web_dork", extra={"referer": url},
            )]
        if "html" not in ctype and "xml" not in ctype:
            return []
        info = extract_og_images(resp.text, url)
        title = info["title"] or ""
        author = info["author"]
        cands: list[Candidate] = []
        for idx, img in enumerate(info["images"]):
            if platform in ("pinterest", "lofter", "zhihu", "tieba", "reddit", "pixiv", "weibo", "web"):
                extra = {"referer": f"https://{urlparse(url).hostname}/", "site": site_label}
                headers = {"Referer": f"https://{urlparse(url).hostname}/"}
                if platform == "pixiv":
                    headers["Referer"] = "https://www.pixiv.net/"
                cands.append(Candidate(
                    platform=platform, kind="image", title=title, page_url=url,
                    image_url=img, thumb_url=img, author=author, query=query,
                    source="web_dork", external_id=f"{platform}_{abs(hash(url)) % 1000000}_{idx}",
                    extra={**extra, "headers": headers},
                ))
        return cands

    def search(self, ctx: SearchContext) -> list[Candidate]:
        out: list[Candidate] = []
        seen_pages: set[str] = set()
        seen_candidates: set[str] = set()
        sites_raw = ctx.options.get("dork_sites") or ctx.settings.get("dork_sites") or ""
        if isinstance(sites_raw, str):
            sites = [s.strip() for s in re.split(r"[\n,]+", sites_raw) if s.strip()]
        else:
            sites = [str(s).strip() for s in sites_raw if str(s).strip()]
        if not sites:
            ctx.info("[Bing 站点检索] 未配置 dork_sites，跳过")
            return out
        queries = ctx.current_queries()[: int(ctx.options.get("dork_queries_per_site", 2))]
        per_site_results = int(ctx.options.get("dork_results_per_query", 15))
        for q in queries:
            for site in sites:
                if not ctx.check_budget() or len(out) >= ctx.max_results:
                    break
                try:
                    results = bing_rss_search(ctx, f"site:{site} {q}", count=per_site_results)
                except Exception as exc:
                    ctx.warning(f"[Bing 站点检索] 查询失败 site:{site}: {exc}")
                    continue
                for r in results[:per_site_results]:
                    if not ctx.check_budget() or len(out) >= ctx.max_results:
                        break
                    url = r.get("url") or ""
                    if not url.startswith(("http://", "https://")):
                        continue
                    if any(skip in url for skip in ("bing.com", "microsoft.com")):
                        continue
                    if url in seen_pages:
                        continue
                    seen_pages.add(url)
                    for c in self._resolve_page(ctx, url, q, site):
                        key = c.dedupe_key()
                        if key in seen_candidates:
                            continue
                        seen_candidates.add(key)
                        c.platform = c.platform or _platform_for_url(url)
                        if r.get("title") and not c.title:
                            c.title = clean_text(r["title"], 300)
                        out.append(c)
                        if len(out) >= ctx.max_results:
                            break
        return out


class BingWebAdapter(BaseAdapter):
    """Open-web Bing RSS discovery without site restriction (for obscure repost sites)."""
    id = "bing_web"
    name = "Bing 全网检索"
    category = "dork"
    kinds = ("image", "video")
    default_enabled = True
    description = "Bing 全网关键词检索并解析页面图片/X 媒体，不限定站点；可发现论坛、个人博客、图床等长尾搬运。"
    homepage = "https://www.bing.com/"
    search_modes = ("keyword",)

    def __init__(self):
        self._dork = WebDorkAdapter()

    def search(self, ctx: SearchContext) -> list[Candidate]:
        out: list[Candidate] = []
        seen_pages: set[str] = set()
        seen_c: set[str] = set()
        for q in ctx.current_queries()[:3]:
            if not ctx.check_budget() or len(out) >= ctx.max_results:
                break
            try:
                results = bing_rss_search(ctx, q, count=20)
            except Exception as exc:
                ctx.warning(f"[Bing 全网检索] 查询失败: {exc}")
                continue
            for r in results[:15]:
                if not ctx.check_budget() or len(out) >= ctx.max_results:
                    break
                url = r.get("url") or ""
                if not url.startswith(("http://", "https://")) or url in seen_pages:
                    continue
                seen_pages.add(url)
                for c in self._dork._resolve_page(ctx, url, q, "web"):
                    key = c.dedupe_key()
                    if key in seen_c:
                        continue
                    seen_c.add(key)
                    if r.get("title") and not c.title:
                        c.title = clean_text(r["title"], 300)
                    out.append(c)
                    if len(out) >= ctx.max_results:
                        break
        return out