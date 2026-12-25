"""Automatic visual clue extraction: OCR text → searchable keywords, platform hints and
fuzzy uploader-name recovery. The user only supplies an image; everything here is automatic.
"""
from __future__ import annotations

import difflib
import re
import threading
import time
from pathlib import Path
from typing import Any, Optional

_OCR_LOCK = threading.Lock()
_OCR_ENGINE = None


def ocr_available() -> bool:
    try:
        import rapidocr_onnxruntime  # noqa: F401
        return True
    except Exception:
        return False


def _get_engine():
    global _OCR_ENGINE
    if _OCR_ENGINE is None:
        with _OCR_LOCK:
            if _OCR_ENGINE is None:
                from rapidocr_onnxruntime import RapidOCR
                _OCR_ENGINE = RapidOCR()
    return _OCR_ENGINE


UI_NOISE_RE = re.compile(
    r"人正在看|人看过|弹幕|已装填|发送|请先登录|登录后|关注|点赞|投币|收藏|分享|转发|评论|"
    r"倍速|清晰度|全屏|小窗|画质|自动连播|连播|选集|下一集|上一集|章节|展开|收起|预约|充电",
    re.I,
)
PLATFORM_HINTS = [
    ("bilibili", ("bilibili", "哔哩哔哩", "b站")),
    ("douyin", ("抖音", "douyin", "tiktok")),
    ("xiaohongshu", ("小红书", "xiaohongshu", "rednote")),
    ("weibo", ("微博", "weibo")),
    ("youtube", ("youtube", "油管")),
    ("kuaishou", ("快手", "kuaishou")),
]
PLATFORM_SUFFIXES = ("bilibili", "douyin", "xiaohongshu", "xiaohongshu", "youtube", "tiktok",
                     "instagram", "weibo", "kuaishou")
LATIN_STOPLIST = {
    "bilibili", "douyin", "xiaohongshu", "youtube", "tiktok", "weibo", "kuaishou",
    "http", "https", "www", "com", "cn", "net", "org", "html", "video", "watch",
    "login", "user", "share", "like", "app", "danmaku", "player",
}
CN_STOPWORDS = set("""
我们 你们 他们 她们 它们 这个 那个 这些 那些 什么 怎么 怎样 为什么 可以 一个 没有 就是 不是
现在 已经 还是 因为 所以 但是 如果 自己 大家 这里 那里 时候 真的 感觉 有点 一下 一次 出来
起来 并 的 了 啊 吗 呢 吧 着 过 和 跟 与 及 在 是 有 就 都 也 很 太 又 再 还 只 才 被 让
给 对 向 从 到 把 将 用 以 为 而 但 却 而且 然后 不过 其实 可能 应该 一直 一些 这种 那种
这个 那个 这么 那么 不是 不得 不会 不能 不要 没人 什么 怎么 如何 哪里 哪个 谁 今天 明天
昨天 刚才 刚刚 现在 之前 之后 以后 以前 时候 时间 东西 事情 问题 方法 方式 样子 感觉
""".split())

_DROP_WORD_PATTERNS = (
    re.compile(r"^(.)\1+$"),  # 哈哈哈 / 啊啊啊
    re.compile(r"^[0-9]+$"),
)


def clean_ocr_text(text: str) -> str:
    txt = re.sub(r"\s+", " ", str(text or "")).strip(" |·•、")
    return txt.strip()


def _split_latin_token(raw: str) -> list[str]:
    tok = raw.strip("_-")
    if not tok:
        return []
    out: list[str] = []
    # strip platform suffix glued by watermark OCR: "AuGoldMCbilibili" → "AuGoldMC"
    low = tok.lower()
    for suf in PLATFORM_SUFFIXES:
        idx = low.rfind(suf)
        if idx >= 3 and idx + len(suf) >= len(low) - 2:
            base = tok[:idx].strip("_-")
            if len(base) >= 3:
                out.append(base)
            return out
    if tok.lower() not in LATIN_STOPLIST and len(tok) >= 3:
        out.append(tok)
    return out


def _cn_keywords(lines: list[str]) -> list[str]:
    text = " ".join(lines)
    try:
        import jieba
        import jieba.posseg as pseg
        tokens = list(pseg.cut(text))
        cands = [(w, flag) for w, flag in tokens if 2 <= len(w) <= 4 and re.fullmatch(r"[\u4e00-\u9fff]+", w)]
        if not cands:
            cands = [(w, "n") for w in jieba.lcut(text)
                     if 2 <= len(w) <= 4 and re.fullmatch(r"[\u4e00-\u9fff]+", w)]
    except Exception:
        # crude fallback: all CJK 2-4 grams split on punctuation
        segs = re.split(r"[\s，。！？、,.!?;；:：·•\-]+", text)
        cands = []
        for seg in segs:
            for n in (2, 3):
                for i in range(0, max(0, len(seg) - n + 1)):
                    cands.append((seg[i:i + n], "n"))
    scores: dict[str, float] = {}
    order: dict[str, int] = {}
    for i, (w, flag) in enumerate(cands):
        if w in CN_STOPWORDS or any(p.match(w) for p in _DROP_WORD_PATTERNS):
            continue
        weight = 1.0
        if flag.startswith("nr") or flag.startswith("nz") or flag in ("n", "ns", "nt", "vn"):
            weight = 1.4
        elif flag in ("v", "a", "ad", "an"):
            weight = 0.8
        else:
            weight = 0.5
        if len(w) == 2:
            weight += 0.15
        scores[w] = scores.get(w, 0.0) + weight
        order.setdefault(w, i)
    ranked = sorted(scores, key=lambda w: (-scores[w], order[w]))
    return ranked[:8]


def extract_clues(lines: list[dict]) -> dict:
    """Turn raw OCR lines into platform hints, Latin tokens, Chinese keywords and queries."""
    kept: list[str] = []
    all_texts: list[str] = []
    for ln in lines or []:
        text = clean_ocr_text(ln.get("text", ""))
        conf = float(ln.get("confidence") or 0.0)
        if not text or conf < 0.45:
            continue
        all_texts.append(text)
        # drop pure UI chrome, but keep sentences that merely contain a UI word plus real content
        stripped = UI_NOISE_RE.sub("", text)
        stripped = re.sub(r"[Qq]?[\d,，]+\s*$", "", stripped).strip(" |·•·")
        if UI_NOISE_RE.search(text) and len(stripped) < 3:
            continue
        if len(stripped) >= 2:
            kept.append(stripped)
    full = " ".join(kept)
    low = full.lower()
    platforms = [pid for pid, keys in PLATFORM_HINTS if any(k in low for k in keys)]

    latin_raw: list[str] = []
    for m in re.finditer(r"(?<![A-Za-z0-9])[A-Za-z][A-Za-z0-9_\-]{2,31}(?![A-Za-z0-9])", full):
        for tok in _split_latin_token(m.group(0)):
            if tok.lower() in LATIN_STOPLIST:
                continue
            if tok not in latin_raw:
                latin_raw.append(tok)
    # A watermark and its platform word are often glued by OCR without spaces.
    for tok in re.findall(r"[A-Za-z][A-Za-z0-9_\-]{3,31}", full):
        for piece in _split_latin_token(tok):
            if piece.lower() not in LATIN_STOPLIST and piece not in latin_raw:
                latin_raw.append(piece)
    # Watermark/uploader IDs usually mix upper+lower case (AuGoldMC) or contain digits,
    # while OCR noise and ordinary subtitle words are all-lowercase or short uppercase
    # tokens (short / tnt). A token on a line that also carries a platform watermark gets
    # top priority; otherwise prefer 6–12 char mixed-case IDs over glued chat-line noise.
    platform_tokens: list[str] = []
    for ln in kept:
        low_ln = ln.lower()
        if any(k in low_ln for _, keys in PLATFORM_HINTS for k in keys) or "bilib" in low_ln:
            for m in re.finditer(r"[A-Za-z][A-Za-z0-9_\-]{2,31}", ln):
                for piece in _split_latin_token(m.group(0)):
                    if piece not in platform_tokens:
                        platform_tokens.append(piece)

    def _latin_rank(tok: str):
        has_upper = any(c.isupper() for c in tok)
        has_lower = any(c.islower() for c in tok)
        mixed = has_upper and has_lower
        has_digits = any(c.isdigit() for c in tok)
        # Pure mixed-case IDs (AuGoldMC, uGoldMc) rank above chat-line names that
        # carry numbers (Dyn559blewup) and above all-lowercase subtitle noise.
        if mixed and not has_digits:
            tier = 0
        elif mixed:
            tier = 1
        elif not has_digits:
            tier = 2
        else:
            tier = 3
        return (tier, abs(len(tok) - 8))

    rest = sorted((t for t in dict.fromkeys(latin_raw) if t not in platform_tokens), key=_latin_rank)
    latin_raw = (platform_tokens + rest)[:5]

    cn = _cn_keywords(kept)
    queries: list[str] = []
    for tok in latin_raw:
        queries.append(tok)
    if cn:
        queries.append(cn[0])
        if len(cn) >= 2:
            queries.append(f"{cn[0]} {cn[1]}")
        if len(cn) >= 3:
            queries.append(f"{cn[0]} {cn[1]} {cn[2]}")
        for w in cn[:6]:
            queries.append(w)
    # full OCR sentence (useful for web dorks / exact-phrase engines)
    long_line = ""
    for k in kept:
        if len(k) >= 12:
            long_line = k[:60]
            break
    if long_line:
        queries.append(long_line)
    queries = list(dict.fromkeys(q.strip() for q in queries if q and len(q.strip()) >= 2))
    return {
        "lines": [{"text": clean_ocr_text(l.get("text", "")), "confidence": round(float(l.get("confidence") or 0), 3)}
                  for l in (lines or []) if clean_ocr_text(l.get("text", ""))],
        "text": full[:600],
        "platform_hints": platforms,
        "latin_tokens": latin_raw,
        "cn_keywords": cn,
        "queries": queries[:16],
        "has_clues": bool(queries),
    }


def run_ocr(image_path: str | Path) -> list[dict]:
    engine = _get_engine()
    res, _ = engine(str(image_path))
    lines: list[dict] = []
    for item in res or []:
        try:
            text = item[1]
            conf = float(item[2])
        except Exception:
            continue
        if text:
            lines.append({"text": str(text), "confidence": conf})
    return lines


def analyze_image(image_path: str | Path, log=None) -> dict:
    """Run OCR + clue extraction. Never raises: returns engine error info instead."""
    base = {"engine": "rapidocr", "available": ocr_available(), "lines": [], "text": "",
            "platform_hints": [], "latin_tokens": [], "cn_keywords": [], "queries": [], "has_clues": False,
            "corrections": []}
    if not base["available"]:
        base["error"] = "rapidocr_onnxruntime 未安装"
        return base
    try:
        lines = run_ocr(image_path)
        info = extract_clues(lines)
        info.update({"engine": "rapidocr", "available": True, "corrections": []})
        if log:
            log("info", f"自动 OCR：识别到 {len(info['lines'])} 行文本 → {len(info['queries'])} 条线索"
                        f"{'；平台提示=' + ','.join(info['platform_hints']) if info['platform_hints'] else ''}",
                ocr=info)
        return info
    except Exception as exc:
        base["error"] = f"{type(exc).__name__}: {str(exc)[:160]}"
        if log:
            log("warning", f"自动 OCR 失败（不影响以图搜图）：{base['error']}")
        return base


BILI_UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
           "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36")
BILI_HEADERS = {
    "User-Agent": BILI_UA,
    "Accept": "application/json, text/plain, */*",
    "Accept-Language": "zh-CN,zh;q=0.9",
    "Referer": "https://search.bilibili.com/",
}


def resolve_latin_tokens(tokens: list[str], http, log=None) -> list[tuple[str, str]]:
    """Recover uploader names clipped by watermark OCR.

    Example: OCR reads "uGoldMc" (leading A cut off at the watermark edge). Bilibili user
    search with one-letter prefix variants returns the real uploader "AuGoldMC".
    Only corrections with high string similarity to a candidate variant are accepted.
    """
    out: list[tuple[str, str]] = []
    if not tokens:
        return out
    try:
        http.request("GET", "https://www.bilibili.com/", headers={"User-Agent": BILI_UA}, retries=1, timeout=15)
    except Exception:
        pass
    prefixes = ("A", "I", "S", "M", "K", "T", "R", "L")
    for token in tokens[:3]:
        if not (4 <= len(token) <= 24) or not re.search(r"[A-Za-z]", token):
            continue
        # Only mixed-case / digit-containing tokens are treated as clipped uploader IDs.
        # All-lowercase common words (short, game, left) must not be "corrected" into
        # unrelated uploader names like Ashort.
        if not ((any(c.isupper() for c in token) and any(c.islower() for c in token))
                or any(c.isdigit() for c in token)):
            continue
        variants = [token] + [p + token for p in prefixes if not token.startswith(p)]
        found = ""
        for var in variants:
            try:
                data = http.get_json(
                    "https://api.bilibili.com/x/web-interface/search/type",
                    params={"search_type": "bili_user", "keyword": var, "page": 1},
                    headers=BILI_HEADERS, referer="https://www.bilibili.com/", retries=1, timeout=15,
                )
            except Exception:
                continue
            if not isinstance(data, dict) or data.get("code") != 0:
                continue
            arr = (data.get("data") or {}).get("result") or []
            best_name, best_ratio = "", 0.0
            for it in arr[:8]:
                uname = str(it.get("uname") or "").strip()
                if not uname:
                    continue
                ratio = difflib.SequenceMatcher(None, var.lower(), uname.lower()).ratio()
                if abs(len(var) - len(uname)) <= 2 and ratio > best_ratio:
                    best_name, best_ratio = uname, ratio
            if best_name and best_ratio >= 0.86:
                found = best_name
                break
            time.sleep(0.15)
        if found and found.lower() != token.lower():
            out.append((token, found))
            if log:
                log("info", f"OCR 纠错：上传者名「{token}」→「{found}」（B站用户搜索相似度校验通过）",
                    original=token, resolved=found)
    return out