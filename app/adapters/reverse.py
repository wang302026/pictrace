"""Reverse image search adapters (Yandex, SauceNAO, IQDB, ascii2d, trace.moe, Baidu, key-based APIs)."""
from __future__ import annotations

import io
import json
import re
from typing import Any, Optional
from urllib.parse import urljoin, quote

from bs4 import BeautifulSoup

from .base import BaseAdapter, Candidate, SearchContext
from .search_engines import parse_yandex_html


def _jpeg_bytes(ctx: SearchContext) -> bytes:
    cached = getattr(ctx, "_target_jpeg", None)
    if cached:
        return cached
    buf = io.BytesIO()
    img = ctx.target.image.convert("RGB")
    # keep original resolution reasonably bounded for upload
    if max(img.size) > 2400:
        img.thumbnail((2400, 2400))
    img.save(buf, format="JPEG", quality=92)
    data = buf.getvalue()
    setattr(ctx, "_target_jpeg", data)
    return data


def _image_candidate(platform: str, *, title: str = "", page_url: str = "", image_url: str = "",
                     author: str = "", query: str = "reverse", extra: Optional[dict] = None,
                     similarity_hint: Optional[float] = None) -> Candidate:
    return Candidate(
        platform=platform, kind="image", title=title[:400], page_url=page_url,
        image_url=image_url, thumb_url=image_url, author=author, query=query, source=platform,
        extra=extra or {}, similarity_hint=similarity_hint,
    )


# --------------------------------------------------------------------------- Yandex reverse
class YandexReverseAdapter(BaseAdapter):
    id = "yandex_reverse"
    name = "Yandex 以图搜图"
    category = "reverse"
    kinds = ("image",)
    default_enabled = True
    description = "Yandex CBIR 以图搜图：优先上传目标图，拿到相似图/来源页后统一严格比对；无需 API Key。"
    homepage = "https://yandex.com/images/"
    search_modes = ("reverse",)

    def search(self, ctx: SearchContext) -> list[Candidate]:
        items: list[dict] = []
        if ctx.image_url.startswith(("http://", "https://")):
            try:
                text = ctx.http.get_text(
                    "https://yandex.com/images/search",
                    params={"rpt": "imageview", "url": ctx.image_url},
                    headers={"Referer": "https://yandex.com/images/"},
                )
                items = parse_yandex_html(text)
            except Exception as exc:
                ctx.warning(f"[Yandex 以图搜图] URL 反查失败，尝试上传: {exc}")
        if not items:
            try:
                resp = ctx.http.request(
                    "POST", "https://yandex.com/images/search",
                    params={"rpt": "imageview", "format": "json",
                            "request": '{"blocks":[{"block":"b-page_type_search-by-image__link"}]}'},
                    files={"upfile": ("blob", _jpeg_bytes(ctx), "image/jpeg")},
                    headers={"Referer": "https://yandex.com/images/"},
                )
                payload = resp.json()
                search_url = ""
                stack = [payload]
                while stack:
                    node = stack.pop()
                    if isinstance(node, dict):
                        for k, v in node.items():
                            if isinstance(v, str) and ("rpt=imageview" in v or "cbir_id=" in v or "/images/search" in v):
                                search_url = v
                                break
                            if isinstance(v, (dict, list)):
                                stack.append(v)
                        if search_url:
                            break
                    elif isinstance(node, list):
                        stack.extend(node)
                if search_url:
                    full = urljoin("https://yandex.com", search_url)
                    text = ctx.http.get_text(full, headers={"Referer": "https://yandex.com/images/"})
                    items = parse_yandex_html(text)
            except Exception as exc:
                ctx.warning(f"[Yandex 以图搜图] 上传反查失败: {exc}")
        out: list[Candidate] = []
        seen: set[str] = set()
        for it in items:
            orig = it["orig"]
            if orig in seen:
                continue
            seen.add(orig)
            page = it["page"] or f"https://yandex.com/images/search?rpt=imageview&url={quote(ctx.image_url)}"
            out.append(_image_candidate(
                "yandex_reverse", title=it["title"], page_url=page, image_url=orig,
                extra={"domain": it["domain"], "referer": "https://yandex.com/"},
            ))
            if len(out) >= ctx.max_results:
                break
        if not out:
            ctx.info("[Yandex 以图搜图] 未得到可解析结果（可能触发验证或接口变更）")
        return out


# --------------------------------------------------------------------------- SauceNAO
class SauceNaoAdapter(BaseAdapter):
    id = "saucenao"
    name = "SauceNAO"
    category = "reverse"
    kinds = ("image",)
    default_enabled = True
    description = "SauceNAO 二次元插画反查（Pixiv/Twitter/Danbooru 等）；匿名网页搜索，配置 saucenao_api_key 后走 JSON API 更稳定。"
    homepage = "https://saucenao.com/"
    search_modes = ("reverse",)
    api_key_setting = "saucenao_api_key"

    def search(self, ctx: SearchContext) -> list[Candidate]:
        out: list[Candidate] = []
        seen: set[str] = set()
        api_key = ctx.settings.get("saucenao_api_key") or ""
        files = {"file": ("image.jpg", _jpeg_bytes(ctx), "image/jpeg")}
        try:
            if api_key:
                data = ctx.http.post_json(
                    "https://saucenao.com/search.php",
                    data={"output_type": 2, "numres": 12, "api_key": api_key},
                    files=files, headers={"Referer": "https://saucenao.com/"},
                )
                for r in (data or {}).get("results") or []:
                    if not isinstance(r, dict):
                        continue
                    header = r.get("header") or {}
                    d = r.get("data") or {}
                    sim = header.get("similarity")
                    try:
                        sim_f = float(sim) / 100.0 if sim is not None and str(sim) != "" else None
                    except Exception:
                        sim_f = None
                    ext = d.get("ext_urls") or []
                    page = ext[0] if ext else ""
                    img = d.get("thumbnail") or ""
                    if not img:
                        continue
                    title = d.get("title") or d.get("eng_name") or d.get("material") or f"SauceNAO #{r.get('header', {}).get('index_id')}"
                    author = d.get("author_name") or d.get("creator") or d.get("member_name") or ""
                    if img in seen:
                        continue
                    seen.add(img)
                    out.append(_image_candidate(
                        "saucenao", title=str(title), page_url=page, image_url=img, author=str(author),
                        similarity_hint=sim_f, extra={"ext_urls": ext, "similarity_raw": sim,
                                                      "pixiv_id": d.get("pixiv_id"), "source": "saucenao_api"},
                    ))
            else:
                resp = ctx.http.request(
                    "POST", "https://saucenao.com/search.php",
                    data={"output_type": 0, "numres": 12},
                    files=files, headers={"Referer": "https://saucenao.com/"},
                )
                soup = BeautifulSoup(resp.text, "lxml")
                blocks = soup.select("div.resultresult") or soup.select("div.result")
                for block in blocks:
                    img_el = block.select_one(".resulttableimage img") or block.select_one("img")
                    if not img_el:
                        continue
                    img = img_el.get("src") or img_el.get("data-src") or ""
                    if img.startswith("//"):
                        img = "https:" + img
                    # SauceNAO returns a placeholder "blocked.gif" when hotlink protection kicks in
                    if not img or img in seen or re.search(r"(blocked|placeholder|loading)\.(gif|png)$", img, re.I):
                        continue
                    title_el = block.select_one(".resulttitle")
                    title = title_el.get_text(" ", strip=True) if title_el else "SauceNAO result"
                    content = block.select_one(".resultcontentcolumn")
                    page = ""
                    if content:
                        a = content.select_one("a[href]")
                        if a:
                            page = urljoin("https://saucenao.com/", a.get("href"))
                    sim_m = re.search(r"(\d+(?:\.\d+)?)\s*%", block.get_text(" ", strip=True))
                    sim_f = float(sim_m.group(1)) / 100.0 if sim_m else None
                    seen.add(img)
                    out.append(_image_candidate(
                        "saucenao", title=title, page_url=page, image_url=img,
                        similarity_hint=sim_f,
                        extra={"source": "saucenao_html", "block_text": block.get_text(" ", strip=True)[:500]},
                    ))
                    if len(out) >= ctx.max_results:
                        break
        except Exception as exc:
            ctx.warning(f"[SauceNAO] 反查失败: {exc}")
        if not out:
            ctx.info("[SauceNAO] 无结果或页面被验证码拦截")
        return out


# --------------------------------------------------------------------------- IQDB
class IqdbAdapter(BaseAdapter):
    id = "iqdb"
    name = "IQDB"
    category = "reverse"
    kinds = ("image",)
    default_enabled = True
    description = "IQDB 动漫图库反查（Danbooru/Konachan/yande.re 等）；免费、无需 Key。"
    homepage = "https://iqdb.org/"
    search_modes = ("reverse",)

    def search(self, ctx: SearchContext) -> list[Candidate]:
        out: list[Candidate] = []
        seen: set[str] = set()
        try:
            resp = ctx.http.request(
                "POST", "https://iqdb.org/",
                files={"file": ("image.jpg", _jpeg_bytes(ctx), "image/jpeg")},
                headers={"Referer": "https://iqdb.org/"},
            )
            soup = BeautifulSoup(resp.text, "lxml")
            if "No relevant matches" in resp.text:
                ctx.info("[IQDB] 无匹配结果")
                return out
            pages = soup.select("#pages div.page")
            for block in pages:
                img_el = block.select_one("img")
                if not img_el or not img_el.get("src"):
                    continue
                img = img_el["src"]
                if img.startswith("//"):
                    img = "https:" + img
                a = block.select_one("a[href]")
                page = ""
                if a:
                    page = a["href"]
                    if page.startswith("//"):
                        page = "https:" + page
                sim_m = re.search(r"(\d+(?:\.\d+)?)\s*%", block.get_text(" ", strip=True))
                sim_f = float(sim_m.group(1)) / 100.0 if sim_m else None
                if img in seen:
                    continue
                seen.add(img)
                out.append(_image_candidate(
                    "iqdb", title=block.get_text(" ", strip=True)[:200], page_url=page, image_url=img,
                    similarity_hint=sim_f, extra={"source": "iqdb"},
                ))
                if len(out) >= ctx.max_results:
                    break
        except Exception as exc:
            ctx.warning(f"[IQDB] 反查失败: {exc}")
        return out


# --------------------------------------------------------------------------- ascii2d
class Ascii2dAdapter(BaseAdapter):
    id = "ascii2d"
    name = "ascii2d"
    category = "reverse"
    kinds = ("image",)
    default_enabled = True
    description = "ascii2d 二次元画像详细检索（色合/特征检索）；可能对服务器 IP 返回 400/403，失败仅记录日志。"
    homepage = "https://ascii2d.net/"
    search_modes = ("reverse",)

    def search(self, ctx: SearchContext) -> list[Candidate]:
        out: list[Candidate] = []
        seen: set[str] = set()
        try:
            resp = ctx.http.request(
                "POST", "https://ascii2d.net/search/file",
                files={"file": ("image.jpg", _jpeg_bytes(ctx), "image/jpeg")},
                headers={"Referer": "https://ascii2d.net/"},
            )
            soup = BeautifulSoup(resp.text, "lxml")
            for box in soup.select(".item-box"):
                img_el = box.select_one(".image img")
                if not img_el or not img_el.get("src"):
                    continue
                img = urljoin("https://ascii2d.net/", img_el["src"])
                links = box.select("a[href]")
                page = ""
                for a in links:
                    href = a.get("href") or ""
                    if href.startswith("http"):
                        page = href
                        break
                if img in seen:
                    continue
                seen.add(img)
                out.append(_image_candidate(
                    "ascii2d", title=box.get_text(" ", strip=True)[:200], page_url=page, image_url=img,
                    extra={"source": "ascii2d"},
                ))
                if len(out) >= ctx.max_results:
                    break
        except Exception as exc:
            ctx.warning(f"[ascii2d] 反查失败（可能被风控拦截）: {exc}")
        return out


# --------------------------------------------------------------------------- trace.moe
class TraceMoeAdapter(BaseAdapter):
    id = "trace_moe"
    name = "trace.moe"
    category = "reverse"
    kinds = ("image", "video")
    default_enabled = True
    description = "trace.moe 动画场景检索：可返回相似动画帧与对应视频片段/时间点，结果会自动进入抽帧复验。"
    homepage = "https://trace.moe/"
    search_modes = ("reverse", "video_scan")

    def search(self, ctx: SearchContext) -> list[Candidate]:
        out: list[Candidate] = []
        seen: set[str] = set()
        try:
            data = ctx.http.post_json(
                "https://api.trace.moe/search",
                params={"cutBorders": ""},
                files={"file": ("image.jpg", _jpeg_bytes(ctx), "image/jpeg")},
                headers={"Referer": "https://trace.moe/"},
            )
        except Exception as exc:
            ctx.warning(f"[trace.moe] 请求失败: {exc}")
            return out
        results = (data or {}).get("result") or []
        for r in results[:12]:
            if not isinstance(r, dict):
                continue
            sim = r.get("similarity")
            sim_f = float(sim) if isinstance(sim, (int, float)) else None
            anilist_raw = r.get("anilist")
            anilist_id = None
            titles: dict = {}
            if isinstance(anilist_raw, dict):
                anilist_id = anilist_raw.get("id")
                t = anilist_raw.get("title")
                if isinstance(t, dict):
                    titles = t
                elif isinstance(t, str):
                    titles = {"native": t}
            elif isinstance(anilist_raw, (int, str)) and str(anilist_raw).isdigit():
                anilist_id = int(anilist_raw)
            title = titles.get("native") or titles.get("romaji") or titles.get("english") or r.get("filename") or "trace.moe"
            page = f"https://anilist.co/anime/{anilist_id}" if anilist_id else "https://trace.moe/"
            from_t = r.get("from")
            extra = {"from": from_t, "to": r.get("to"), "similarity_hint": sim, "filename": r.get("filename"),
                     "anilist_id": anilist_id, "episode": r.get("episode")}
            img = r.get("image") or ""
            if img and img not in seen:
                seen.add(img)
                out.append(_image_candidate(
                    "trace_moe", title=str(title), page_url=page, image_url=img,
                    query="reverse", similarity_hint=sim_f, extra=extra,
                ))
            video = r.get("video") or ""
            if video and ("video:" + video) not in seen and len([c for c in out if c.kind == "video"]) < 3:
                seen.add("video:" + video)
                out.append(Candidate(
                    platform="trace_moe", kind="video", title=f"{title} @ {from_t or 0:.1f}s",
                    page_url=page, image_url=img, thumb_url=img, video_url=video,
                    query="reverse", source="trace_moe", similarity_hint=sim_f,
                    extra={**extra, "timestamp_hint": from_t, "headers": {"Referer": "https://trace.moe/"}},
                ))
            if len(out) >= ctx.max_results:
                break
        if not out:
            ctx.info("[trace.moe] 无匹配结果")
        return out


# --------------------------------------------------------------------------- Baidu reverse
def _extract_image_urls_from_html(text: str) -> list[str]:
    urls: list[str] = []
    seen: set[str] = set()
    patterns = [
        r'https?://[^\s"\'<>\\]+?\.(?:jpg|jpeg|png|webp)(?:\?[^\s"\'<>\\]*)?',
        r'"thumbURL":"(https?://[^"]+)"', r'"thumbUrl":"(https?://[^"]+)"',
        r'"objURL":"(https?://[^"]+)"', r'"fromURL":"(https?://[^"]+)"',
        r'"middleUrl":"(https?://[^"]+)"',
    ]
    skip_hosts = ("baidu.com/logo", "gstatic", "baidu-content", "bdstatic.com/static", "h.bdimg.com")
    for pat in patterns:
        for m in re.finditer(pat, text or ""):
            u = m.group(1) if m.groups() else m.group(0)
            u = u.replace("\\/", "/").replace("\\u002F", "/")
            if any(s in u for s in skip_hosts):
                continue
            if u not in seen:
                seen.add(u)
                urls.append(u)
    return urls


class BaiduReverseAdapter(BaseAdapter):
    id = "baidu_reverse"
    name = "百度识图"
    category = "reverse"
    kinds = ("image",)
    default_enabled = True
    description = "百度识图上传接口（graph.baidu.com），返回相似图片来源页；接口有时变更，失败仅记日志。"
    homepage = "https://graph.baidu.com/"
    search_modes = ("reverse",)

    def search(self, ctx: SearchContext) -> list[Candidate]:
        out: list[Candidate] = []
        try:
            resp = ctx.http.request(
                "POST", "https://graph.baidu.com/upload",
                params={"tn": "pc", "from": "pc", "image_source": "PC_UPLOAD_SEARCH_FILE"},
                files={"image": ("image.jpg", _jpeg_bytes(ctx), "image/jpeg")},
                headers={"Referer": "https://graph.baidu.com/", "Origin": "https://graph.baidu.com"},
            )
            payload = resp.json()
            result_url = ((payload or {}).get("data") or {}).get("url") or ""
            if not result_url:
                ctx.info("[百度识图] 上传接口未返回结果页")
                return out
            page_html = ctx.http.get_text(result_url, headers={"Referer": "https://graph.baidu.com/", "User-Agent": ctx.settings.get("user_agent")})
            img_urls = _extract_image_urls_from_html(page_html)
            for u in img_urls[: ctx.max_results]:
                out.append(_image_candidate(
                    "baidu_reverse", title="百度识图结果", page_url=result_url, image_url=u,
                    extra={"source": "baidu_graph", "result_page": result_url},
                ))
            if not out:
                ctx.info("[百度识图] 结果页无可提取图片")
        except Exception as exc:
            ctx.warning(f"[百度识图] 反查失败: {exc}")
        return out


# --------------------------------------------------------------------------- API-key adapters
class GoogleLensSerpAdapter(BaseAdapter):
    id = "google_lens_api"
    name = "Google Lens (SerpAPI)"
    category = "reverse"
    kinds = ("image",)
    needs_auth = True
    default_enabled = False
    description = "通过 SerpAPI 调用 Google Lens 可视化搜索；需要配置 serpapi_key，且任务使用公网图片 URL 或上传图（SerpAPI 接受 url）。"
    homepage = "https://serpapi.com/google-lens-api"
    search_modes = ("reverse",)
    api_key_setting = "serpapi_key"
    auth_note = "需 serpapi_key；仅支持公网 image_url（本应用上传本地图时可先用图床/对象存储生成 URL）。"

    def availability(self, settings: dict) -> tuple[bool, str]:
        if not settings.get("serpapi_key"):
            return False, "未配置 serpapi_key"
        return True, ""

    def search(self, ctx: SearchContext) -> list[Candidate]:
        key = ctx.settings.get("serpapi_key") or ""
        if not key:
            ctx.warning("[Google Lens] 未配置 serpapi_key，跳过")
            return []
        if not ctx.image_url.startswith(("http://", "https://")):
            ctx.warning("[Google Lens] 需要公网图片 URL（当前为本地图片），跳过")
            return []
        out: list[Candidate] = []
        seen: set[str] = set()
        try:
            data = ctx.http.get_json(
                "https://serpapi.com/search.json",
                params={"engine": "google_lens", "url": ctx.image_url, "api_key": key},
            )
            for m in (data or {}).get("visual_matches") or []:
                if not isinstance(m, dict):
                    continue
                link = m.get("link") or ""
                img = m.get("image") or m.get("thumbnail") or ""
                if not img or img in seen:
                    continue
                seen.add(img)
                out.append(_image_candidate(
                    "google_lens_api", title=m.get("title") or "", page_url=link, image_url=img,
                    author=m.get("source") or "", extra={"source": "google_lens_serpapi", "thumbnail": m.get("thumbnail")},
                ))
                if len(out) >= ctx.max_results:
                    break
        except Exception as exc:
            ctx.warning(f"[Google Lens] SerpAPI 请求失败: {exc}")
        return out


class BingVisualSearchAdapter(BaseAdapter):
    id = "bing_visual_api"
    name = "Bing Visual Search"
    category = "reverse"
    kinds = ("image",)
    needs_auth = True
    default_enabled = False
    description = "微软 Bing Visual Search 官方 API（上传图片文件），需要 bing_visual_search_key（Azure 资源 Key）。"
    homepage = "https://www.microsoft.com/en-us/bing/apis/bing-visual-search-api"
    search_modes = ("reverse",)
    api_key_setting = "bing_visual_search_key"
    auth_note = "需 bing_visual_search_key"

    def availability(self, settings: dict) -> tuple[bool, str]:
        if not settings.get("bing_visual_search_key"):
            return False, "未配置 bing_visual_search_key"
        return True, ""

    def search(self, ctx: SearchContext) -> list[Candidate]:
        key = ctx.settings.get("bing_visual_search_key") or ""
        if not key:
            ctx.warning("[Bing Visual Search] 未配置 bing_visual_search_key，跳过")
            return []
        out: list[Candidate] = []
        seen: set[str] = set()
        try:
            resp = ctx.http.request(
                "POST", "https://api.bing.microsoft.com/v7.0/images/visualsearch",
                files={"image": ("image.jpg", _jpeg_bytes(ctx), "image/jpeg")},
                headers={"Ocp-Apim-Subscription-Key": key},
                timeout=30, retries=1,
            )
            data = resp.json()
            stack = [data]
            while stack and len(out) < ctx.max_results:
                node = stack.pop()
                if isinstance(node, dict):
                    img = node.get("contentUrl") or node.get("thumbnailUrl") or ""
                    page = node.get("hostPageUrl") or node.get("pageUrl") or ""
                    if img and (page or node.get("name")):
                        if img not in seen:
                            seen.add(img)
                            out.append(_image_candidate(
                                "bing_visual_api", title=node.get("name") or "", page_url=page, image_url=img,
                                extra={"source": "bing_visual_search", "thumbnail": node.get("thumbnailUrl")},
                            ))
                    for v in node.values():
                        if isinstance(v, (dict, list)):
                            stack.append(v)
                elif isinstance(node, list):
                    stack.extend(node)
        except Exception as exc:
            ctx.warning(f"[Bing Visual Search] 请求失败: {exc}")
        return out


class TinEyeApiAdapter(BaseAdapter):
    id = "tineye_api"
    name = "TinEye API"
    category = "reverse"
    kinds = ("image",)
    needs_auth = True
    default_enabled = False
    description = "TinEye 官方付费 API（上传图片，返回匹配页/最早来源）；需在设置中配置 tineye_api_key。"
    homepage = "https://tineye.com/"
    search_modes = ("reverse",)
    api_key_setting = "tineye_api_key"
    auth_note = "需 tineye_api_key（商业 API 额度）"

    def availability(self, settings: dict) -> tuple[bool, str]:
        if not settings.get("tineye_api_key"):
            return False, "未配置 tineye_api_key"
        return True, ""

    def search(self, ctx: SearchContext) -> list[Candidate]:
        key = ctx.settings.get("tineye_api_key") or ""
        if not key:
            ctx.warning("[TinEye] 未配置 tineye_api_key，跳过")
            return []
        out: list[Candidate] = []
        seen: set[str] = set()
        try:
            data = ctx.http.post_json(
                "https://api.tineye.com/rest/search/",
                data={"api_key": key},
                files={"image": ("image.jpg", _jpeg_bytes(ctx), "image/jpeg")},
                headers={"x-api-version": "2"},
                timeout=30, retries=1,
            )
            matches = ((data or {}).get("results") or {}).get("matches") or []
            for m in matches:
                if not isinstance(m, dict):
                    continue
                img = m.get("image_url") or ""
                page = m.get("backlink") or ""
                if not img or img in seen:
                    continue
                seen.add(img)
                score = m.get("score")
                out.append(_image_candidate(
                    "tineye_api", title="TinEye match", page_url=page, image_url=img,
                    similarity_hint=float(score) if isinstance(score, (int, float)) else None,
                    extra={"source": "tineye_api", "width": m.get("width"), "height": m.get("height")},
                ))
                if len(out) >= ctx.max_results:
                    break
        except Exception as exc:
            ctx.warning(f"[TinEye] API 请求失败: {exc}")
        return out