"""Image fingerprinting and strict same-picture matching engine.

Metrics
-------
- Multi-scale normalised cross-correlation template matching (forward + reverse crop match)
- DCT pHash, dHash, aHash, wHash (64-bit each)
- HSV/RGB colour histogram cosine similarity
- ORB feature match score (evidence only, capped boost)

Final score = 0.64 * template + 0.28 * hash_sim + 0.08 * color_sim
A candidate is a HIT only when final score >= configured threshold (default 0.85).
Video frames use 0.68 * template + 0.24 * crop_hash_sim + 0.08 * crop_color_sim.
"""
from __future__ import annotations

import hashlib
import io
import math
from dataclasses import dataclass, asdict
from pathlib import Path
from typing import Any, Optional

import cv2
import numpy as np
from PIL import Image, ImageOps


def _bits_to_hex(bits: np.ndarray) -> str:
    arr = np.asarray(bits, dtype=np.uint8).reshape(-1)
    n = len(arr)
    value = 0
    for b in arr:
        value = (value << 1) | int(bool(b))
    return f"{value:0{(n + 3) // 4}x}"


def _hex_to_int(hex_str: str) -> int:
    try:
        return int(hex_str, 16)
    except Exception:
        return 0


def _hamming_sim(a: str, b: str) -> float:
    x = _hex_to_int(a) ^ _hex_to_int(b)
    bits = max(len(a), len(b)) * 4 or 64
    return 1.0 - x.bit_count() / float(bits)


def load_pil_image(source: bytes | str | Path) -> Image.Image:
    """Load an image safely from bytes or path and normalise orientation/mode."""
    if isinstance(source, (str, Path)):
        img = Image.open(source)
    else:
        img = Image.open(io.BytesIO(source))
    img = ImageOps.exif_transpose(img)
    if img.mode in ("RGBA", "LA", "P"):
        rgba = img.convert("RGBA")
        bg = Image.new("RGB", rgba.size, (255, 255, 255))
        bg.paste(rgba, mask=rgba.split()[-1])
        img = bg
    elif img.mode != "RGB":
        img = img.convert("RGB")
    return img


def pil_to_cv_bgr(img: Image.Image) -> np.ndarray:
    arr = np.asarray(img.convert("RGB"))
    return cv2.cvtColor(arr, cv2.COLOR_RGB2BGR)


def cv_bgr_to_pil(arr: np.ndarray) -> Image.Image:
    rgb = cv2.cvtColor(arr, cv2.COLOR_BGR2RGB)
    return Image.fromarray(rgb)


def compute_hashes(img: Image.Image) -> dict[str, str]:
    gray = img.convert("L")

    # aHash 8x8
    small = np.asarray(gray.resize((8, 8), Image.Resampling.LANCZOS), dtype=np.float32)
    a_bits = small > small.mean()

    # dHash 9x8
    small = np.asarray(gray.resize((9, 8), Image.Resampling.LANCZOS), dtype=np.float32)
    d_bits = small[:, 1:] > small[:, :-1]

    # pHash DCT 32x32 -> 8x8 excluding DC
    arr = np.asarray(gray.resize((32, 32), Image.Resampling.LANCZOS), dtype=np.float64)
    dct = cv2.dct(arr)[:8, :8].flatten()
    med = np.median(dct[1:])
    p_bits = dct > med

    # wHash DCT 16x16 -> 8x8? use 16x16 resize DCT 8x8 with mean
    arr = np.asarray(gray.resize((32, 32), Image.Resampling.LANCZOS), dtype=np.float64)
    dct2 = cv2.dct(arr)[:8, :8].flatten()
    w_bits = dct2 > dct2.mean()

    return {
        "phash": _bits_to_hex(p_bits),
        "dhash": _bits_to_hex(d_bits),
        "ahash": _bits_to_hex(a_bits),
        "whash": _bits_to_hex(w_bits),
    }


def color_histogram(img: Image.Image, bins: int = 16) -> np.ndarray:
    rgb = np.asarray(img.convert("RGB").resize((96, 96), Image.Resampling.BILINEAR), dtype=np.float32) / 255.0
    hist = []
    for ch in range(3):
        h, _ = np.histogram(rgb[:, :, ch], bins=bins, range=(0.0, 1.0))
        hist.append(h.astype(np.float32))
    # coarse HSV histogram adds chroma sensitivity
    hsv = cv2.cvtColor((rgb * 255).astype(np.uint8), cv2.COLOR_RGB2HSV)
    for ch, nb, rng in ((0, 12, (0, 180)), (1, 8, (0, 256)), (2, 8, (0, 256))):
        h, _ = np.histogram(hsv[:, :, ch], bins=nb, range=rng)
        hist.append(h.astype(np.float32) * 0.5)
    vec = np.concatenate(hist)
    norm = np.linalg.norm(vec)
    return vec / norm if norm > 1e-9 else vec


def _gray_for_match(img: Image.Image, max_side: int = 384) -> np.ndarray:
    gray = cv2.cvtColor(np.asarray(img.convert("RGB")), cv2.COLOR_RGB2GRAY)
    h, w = gray.shape[:2]
    mx = max(h, w)
    if mx > max_side:
        s = max_side / float(mx)
        gray = cv2.resize(gray, (max(1, int(w * s)), max(1, int(h * s))), interpolation=cv2.INTER_AREA)
    if max(gray.shape[:2]) > 80:
        gray = cv2.GaussianBlur(gray, (3, 3), 0)
    return gray


def _valid_gray(g: np.ndarray) -> bool:
    return g.size > 0 and float(g.std()) > 3.0


def multi_scale_template(target_gray: np.ndarray, cand_gray: np.ndarray) -> tuple[float, float, Optional[tuple]]:
    """Match target (square-ish) somewhere inside candidate across scales.
    Returns (best_score, scale, box=(x,y,w,h)).
    """
    if not _valid_gray(target_gray) or not _valid_gray(cand_gray):
        return 0.0, 0.0, None
    ch, cw = cand_gray.shape[:2]
    best = 0.0
    best_scale = 0.0
    best_box = None
    th, tw = target_gray.shape[:2]
    aspect = tw / float(th) if th else 1.0
    # forward: put target inside candidate at many sizes relative to candidate min side
    base_scales = (0.14, 0.18, 0.22, 0.27, 0.32, 0.38, 0.44, 0.50, 0.57, 0.64, 0.72, 0.80, 0.89, 0.96, 1.0)

    def _try_scale(s: float):
        nonlocal best, best_scale, best_box
        side_h = int(round(min(ch, cw) * s))
        if side_h < 20:
            return
        side_w = int(round(side_h * aspect))
        if side_w > cw or side_h > ch or side_w < 16 or side_h < 16:
            return
        tpl = cv2.resize(target_gray, (side_w, side_h), interpolation=cv2.INTER_AREA)
        if not _valid_gray(tpl):
            return
        res = cv2.matchTemplate(cand_gray, tpl, cv2.TM_CCOEFF_NORMED)
        _, max_val, _, max_loc = cv2.minMaxLoc(res)
        val = float(max_val)
        if math.isnan(val):
            return
        if val > best:
            best = val
            best_scale = s
            best_box = (int(max_loc[0]), int(max_loc[1]), side_w, side_h)

    for s in base_scales:
        _try_scale(s)
    if best_scale > 0 and best >= 0.25:
        for s2 in (best_scale - 0.035, best_scale - 0.02, best_scale + 0.02, best_scale + 0.035):
            if 0.08 < s2 < 1.05:
                _try_scale(s2)
    return min(1.0, max(0.0, best)), best_scale, best_box


def reverse_crop_match(target_gray: np.ndarray, cand_gray: np.ndarray) -> float:
    """Check whether the candidate is a zoomed/cropped version of the target."""
    th, tw = target_gray.shape[:2]
    ch, cw = cand_gray.shape[:2]
    if th < 20 or tw < 20 or ch < 16 or cw < 16:
        return 0.0
    # Resize candidate down to reasonable template scales and slide over the target
    base_side = min(th, tw)
    best = 0.0
    aspect = cw / float(ch)
    for s in (0.25, 0.35, 0.5, 0.65, 0.8, 1.0):
        h = int(round(base_side * s))
        w = int(round(h * aspect))
        if h < 16 or w < 16 or h > th or w > tw:
            continue
        tpl = cv2.resize(cand_gray, (w, h), interpolation=cv2.INTER_AREA)
        if not _valid_gray(tpl):
            continue
        res = cv2.matchTemplate(target_gray, tpl, cv2.TM_CCOEFF_NORMED)
        val = float(res.max())
        if not math.isnan(val) and val > best:
            best = val
    return min(1.0, max(0.0, best))


def orb_similarity(target_gray: np.ndarray, cand_gray: np.ndarray) -> float:
    try:
        orb = cv2.ORB_create(nfeatures=600)
        kp1, des1 = orb.detectAndCompute(target_gray, None)
        if des1 is None or len(kp1) < 8:
            return 0.0
        kp2, des2 = orb.detectAndCompute(cand_gray, None)
        if des2 is None or len(kp2) < 8:
            return 0.0
        matcher = cv2.BFMatcher(cv2.NORM_HAMMING, crossCheck=False)
        knn = matcher.knnMatch(des1, des2, k=2)
        good = [m for pair in knn if len(pair) == 2 for m, n in [pair] if m.distance < 0.75 * n.distance]
        denom = max(14.0, min(len(des1), len(des2), 120) * 0.30)
        return float(min(1.0, len(good) / denom))
    except Exception:
        return 0.0


@dataclass
class MatchResult:
    score: float
    template: float
    hash_sim: float
    phash: float
    dhash: float
    ahash: float
    whash: float
    color: float
    feature: float
    scale: float = 0.0
    bbox: Optional[list[int]] = None
    mode: str = "image"
    notes: str = ""
    variant: str = ""
    gate_ok: bool = True

    def to_dict(self) -> dict:
        return asdict(self)


@dataclass
class ImageFingerprint:
    width: int
    height: int
    sha256: str
    hashes: dict[str, str]
    color: np.ndarray
    gray: np.ndarray

    @classmethod
    def from_pil(cls, img: Image.Image) -> "ImageFingerprint":
        raw = io.BytesIO()
        img.save(raw, format="PNG")
        return cls(
            width=img.width,
            height=img.height,
            sha256=hashlib.sha256(raw.getvalue()).hexdigest(),
            hashes=compute_hashes(img),
            color=color_histogram(img),
            gray=_gray_for_match(img),
        )

    def info(self) -> dict:
        return {
            "width": self.width,
            "height": self.height,
            "sha256": self.sha256,
            "hashes": self.hashes,
        }


def _longest_active_run(mask: np.ndarray) -> tuple[int, int, int]:
    """Return (length, start, end) of longest True run, bridging tiny gaps."""
    m = np.asarray(mask, dtype=np.uint8).reshape(1, -1)
    if m.size == 0:
        return 0, 0, 0
    gap = max(1, int(m.shape[1] * 0.012))
    kernel = np.ones((1, gap * 2 + 1), np.uint8)
    try:
        m = cv2.morphologyEx(m, cv2.MORPH_CLOSE, kernel).ravel()
    except Exception:
        m = m.ravel()
    best = (0, 0, 0)
    i = 0
    n = len(m)
    while i < n:
        if m[i]:
            j = i
            while j + 1 < n and m[j + 1]:
                j += 1
            if j - i + 1 > best[0]:
                best = (j - i + 1, i, j + 1)
            i = j + 1
        else:
            i += 1
    return best


def find_content_box(img: Image.Image) -> Optional[tuple[int, int, int, int]]:
    """Detect letterbox / sidebar / UI frame around the actual picture.

    Active columns/rows are those with real visual variance or brightness; pure black
    bars, white borders and flat UI sidebars are excluded. Returns (x0, y0, x1, y1) or None.
    """
    try:
        if img is None or img.width < 48 or img.height < 48:
            return None
        arr = np.asarray(img.convert("RGB"))
        h, w = arr.shape[:2]
        gray = cv2.cvtColor(arr, cv2.COLOR_RGB2GRAY).astype(np.float32)
        col_mean = gray.mean(axis=0)
        col_std = gray.std(axis=0)
        active_col = (col_mean > 24) & ((col_std > 5.0) | (col_mean > 58))
        run = _longest_active_run(active_col)
        trimmed_x = False
        if run[0] >= w * 0.965:
            x0, x1 = 0, w
        elif run[0] >= w * 0.34:
            x0, x1 = run[1], run[2]
            trimmed_x = True
        else:
            return None
        sub = gray[:, x0:x1]
        row_mean = sub.mean(axis=1)
        row_std = sub.std(axis=1)
        active_row = (row_mean > 24) & ((row_std > 5.0) | (row_mean > 58))
        run2 = _longest_active_run(active_row)
        trimmed_y = False
        if run2[0] >= h * 0.965:
            y0, y1 = 0, h
        elif run2[0] >= h * 0.34:
            y0, y1 = run2[1], run2[2]
            trimmed_y = True
        else:
            return None
        if not (trimmed_x or trimmed_y):
            return None
        pad_x = int((x1 - x0) * 0.012)
        pad_y = int((y1 - y0) * 0.012)
        box = (max(0, x0 - pad_x), max(0, y0 - pad_y), min(w, x1 + pad_x), min(h, y1 + pad_y))
        bw, bh = box[2] - box[0], box[3] - box[1]
        if bw < 32 or bh < 32 or bw * bh < 0.22 * w * h:
            return None
        # require a meaningful trim (not just a couple of pixels)
        if (w - bw) < w * 0.02 and (h - bh) < h * 0.02:
            return None
        return box
    except Exception:
        return None


def _center_crop(img: Image.Image, ratio: float = 0.82) -> Image.Image:
    w, h = img.size
    cw, ch = max(16, int(w * ratio)), max(16, int(h * ratio))
    x0 = (w - cw) // 2
    y0 = (h - ch) // 2
    return img.crop((x0, y0, x0 + cw, y0 + ch))


@dataclass
class TargetVariant:
    name: str
    image: Image.Image
    fingerprint: ImageFingerprint
    gray: np.ndarray
    penalty: float
    aspect: float


class TargetImage:
    """Target image with automatic letterbox/UI trimming and multi-ROI matching."""

    def __init__(self, source: bytes | str | Path):
        self.image = load_pil_image(source)
        self.fingerprint = ImageFingerprint.from_pil(self.image)
        self._gray_512 = self.fingerprint.gray
        self.content_box = find_content_box(self.image)
        variants: list[TargetVariant] = [
            TargetVariant("full", self.image, self.fingerprint, self.fingerprint.gray, 0.0,
                          self.image.width / float(max(1, self.image.height)))
        ]
        if self.content_box:
            x0, y0, x1, y1 = self.content_box
            content = self.image.crop((x0, y0, x1, y1))
            fp = ImageFingerprint.from_pil(content)
            variants.append(TargetVariant("content", content, fp, fp.gray, 0.015,
                                          content.width / float(max(1, content.height))))
            inner = _center_crop(content, 0.84)
            fp2 = ImageFingerprint.from_pil(inner)
            variants.append(TargetVariant("content_inner", inner, fp2, fp2.gray, 0.025,
                                          inner.width / float(max(1, inner.height))))
        self.variants = variants
        self._coarse_templates: Optional[list[np.ndarray]] = None
        self._coarse_lock = __import__("threading").Lock()

    @property
    def hashes(self) -> dict:
        return self.fingerprint.hashes

    @property
    def phash_hex(self) -> str:
        return self.fingerprint.hashes["phash"]

    def info(self) -> dict:
        info = self.fingerprint.info()
        info["fingerprint_summary"] = (
            f"pHash={self.fingerprint.hashes['phash']} dHash={self.fingerprint.hashes['dhash']}"
        )
        info["content_box"] = list(self.content_box) if self.content_box else None
        info["variants"] = [v.name for v in self.variants]
        return info

    # ------------------------------------------------------------------ images
    def _compare_variant(self, tv: TargetVariant, cand_fp: ImageFingerprint, *,
                         fast: bool = False, cand_penalty: float = 0.0) -> MatchResult:
        h1, h2 = tv.fingerprint.hashes, cand_fp.hashes
        p = _hamming_sim(h1["phash"], h2["phash"])
        d = _hamming_sim(h1["dhash"], h2["dhash"])
        a = _hamming_sim(h1["ahash"], h2["ahash"])
        w = _hamming_sim(h1["whash"], h2["whash"])
        hash_sim = 0.58 * p + 0.24 * d + 0.12 * a + 0.06 * w
        color = float(np.dot(tv.fingerprint.color, cand_fp.color))

        fwd, scale, box = multi_scale_template(tv.gray, cand_fp.gray)
        rev = reverse_crop_match(tv.gray, cand_fp.gray) if fwd < 0.965 else 0.0
        template = max(fwd, rev)
        feature = 0.0
        if not fast and template >= 0.30:
            feature = orb_similarity(tv.gray, cand_fp.gray)

        combined = 0.64 * template + 0.28 * hash_sim + 0.08 * max(0.0, color)
        if feature >= 0.5 and template >= 0.35:
            combined += 0.03 * (feature - 0.5) / 0.5
        combined = combined - float(tv.penalty) - float(cand_penalty)
        combined = float(min(1.0, max(0.0, combined)))
        gate_ok = bool(template >= 0.68 and hash_sim >= 0.62)
        return MatchResult(
            score=round(combined, 4),
            template=round(template, 4),
            hash_sim=round(hash_sim, 4),
            phash=round(p, 4),
            dhash=round(d, 4),
            ahash=round(a, 4),
            whash=round(w, 4),
            color=round(max(0.0, color), 4),
            feature=round(feature, 4),
            scale=round(scale, 3),
            bbox=list(box) if box else None,
            mode="image",
            notes=("reverse-crop" if rev > fwd else ("forward" if fwd >= 0.965 else "")),
            variant=tv.name,
            gate_ok=gate_ok,
        )

    def _candidate_variants(self, image: Image.Image) -> list[tuple[str, ImageFingerprint, float]]:
        out = [("", ImageFingerprint.from_pil(image), 0.0)]
        box = find_content_box(image)
        if box:
            x0, y0, x1, y1 = box
            crop = image.crop((x0, y0, x1, y1))
            out.append(("cand_crop", ImageFingerprint.from_pil(crop), 0.02))
        return out

    def compare_image(self, image: Image.Image, *, fast: bool = False) -> MatchResult:
        # 1) full target vs raw candidate first (fast path for exact same picture)
        base_fp = ImageFingerprint.from_pil(image)
        best = self._compare_variant(self.variants[0], base_fp, fast=fast)
        if best.score >= 0.90:
            return best
        cands = [("", base_fp, 0.0)]
        box = find_content_box(image)
        if box:
            x0, y0, x1, y1 = box
            cands.append(("cand_crop", ImageFingerprint.from_pil(image.crop((x0, y0, x1, y1))), 0.02))
        # 2) if some signal exists, try auto-trimmed / center variants on both sides
        if best.score >= 0.22 or self.content_box:
            for tv in self.variants:
                for cname, cfp, cpen in cands:
                    if tv.name == "full" and cname == "":
                        continue
                    if best.score < 0.22 and tv.name == "content_inner":
                        continue
                    res = self._compare_variant(tv, cfp, fast=fast, cand_penalty=cpen)
                    if res.score > best.score:
                        best = res
        if best.variant and best.variant != "full":
            best.notes = (best.notes + f" [{best.variant}]").strip()
        return best

    def compare_image_bytes(self, data: bytes, *, fast: bool = False) -> MatchResult:
        img = load_pil_image(data)
        return self.compare_image(img, fast=fast)

    def compare_image_path(self, path: str | Path, *, fast: bool = False) -> MatchResult:
        img = load_pil_image(path)
        return self.compare_image(img, fast=fast)

    # ------------------------------------------------------------------ frames
    def _ensure_coarse_templates(self) -> list[np.ndarray]:
        if self._coarse_templates is not None:
            return self._coarse_templates
        with self._coarse_lock:
            if self._coarse_templates is not None:
                return self._coarse_templates
            # primary variant: inner content crop when available (avoids UI overlays / letterbox)
            tv = next((v for v in self.variants if v.name == "content_inner"), self.variants[0])
            if tv.name == "full" and len(self.variants) > 1:
                tv = self.variants[1]
            gray = tv.gray
            th, tw = gray.shape[:2]
            aspect = tw / float(max(1, th))
            frame_h, frame_w = 144, 256
            fracs = (1.0, 0.82, 0.66, 0.54, 0.44, 0.35) if aspect < 1.32 else (1.0, 0.82, 0.67, 0.56, 0.47)
            tpls: list[np.ndarray] = []
            for frac in fracs:
                hh = int(round(frame_h * frac))
                ww = int(round(hh * aspect))
                if hh < 22 or ww < 22 or hh > frame_h or ww > frame_w:
                    continue
                tpl = cv2.resize(gray, (ww, hh), interpolation=cv2.INTER_AREA)
                if _valid_gray(tpl):
                    tpls.append(tpl)
            if not tpls:
                tpls = [cv2.resize(gray, (min(frame_w, max(24, int(frame_h * aspect))), frame_h))]
            self._coarse_templates = tpls
            return tpls

    def coarse_frame_score(self, frame_bgr: np.ndarray) -> float:
        """Very fast gate at ~256x144 with 3-4 templates; >= gate triggers full scoring."""
        if frame_bgr is None or frame_bgr.size == 0:
            return 0.0
        h, w = frame_bgr.shape[:2]
        if h < 8 or w < 8:
            return 0.0
        fh = 144
        fw = max(32, int(round(w * fh / float(h))))
        fw = min(fw, 512)
        try:
            small = cv2.resize(frame_bgr, (fw, fh), interpolation=cv2.INTER_AREA)
            gray = cv2.cvtColor(small, cv2.COLOR_BGR2GRAY)
            gray = cv2.GaussianBlur(gray, (3, 3), 0)
        except Exception:
            return 0.0
        if not _valid_gray(gray):
            return 0.0
        best = 0.0
        for tpl in self._ensure_coarse_templates():
            if tpl.shape[0] > gray.shape[0] or tpl.shape[1] > gray.shape[1]:
                continue
            try:
                res = cv2.matchTemplate(gray, tpl, cv2.TM_CCOEFF_NORMED)
                val = float(res.max())
            except Exception:
                continue
            if not math.isnan(val) and val > best:
                best = val
        return float(min(1.0, max(0.0, best)))

    def compare_frame_bgr(self, frame_bgr: np.ndarray, *, fast: bool = True) -> MatchResult:
        """Full frame scoring across target ROI variants; used after coarse gate / at peaks."""
        if frame_bgr is None or frame_bgr.size == 0:
            return MatchResult(0, 0, 0, 0, 0, 0, 0, 0, 0, mode="frame", gate_ok=False)
        h, w = frame_bgr.shape[:2]
        scale_frame = 1.0
        max_side = 640
        if max(h, w) > max_side:
            scale_frame = max_side / float(max(h, w))
            frame_small = cv2.resize(frame_bgr, (max(1, int(w * scale_frame)), max(1, int(h * scale_frame))),
                                     interpolation=cv2.INTER_AREA)
        else:
            frame_small = frame_bgr
        fh, fw = frame_small.shape[:2]
        gray_frame = cv2.cvtColor(frame_small, cv2.COLOR_BGR2GRAY)
        if max(fh, fw) > 80:
            gray_frame = cv2.GaussianBlur(gray_frame, (3, 3), 0)
        if not _valid_gray(gray_frame):
            return MatchResult(0, 0, 0, 0, 0, 0, 0, 0, 0, mode="frame", gate_ok=False)

        overall = MatchResult(0, 0, 0, 0, 0, 0, 0, 0, 0, mode="frame", gate_ok=False)
        for tv in self.variants:
            th, tw = tv.gray.shape[:2]
            aspect = tw / float(th) if th else 1.0
            best_t = 0.0
            best_box = None
            best_frac = 0.0
            def _try_frac(frac: float):
                nonlocal best_t, best_box, best_frac
                side_h = int(round(min(fh, fw) * frac))
                side_h = min(side_h, fh)
                side_w = int(round(side_h * aspect))
                if side_h < 18 or side_w < 18 or side_w > fw or side_h > fh:
                    return
                tpl = cv2.resize(tv.gray, (side_w, side_h), interpolation=cv2.INTER_AREA)
                if not _valid_gray(tpl):
                    return
                res = cv2.matchTemplate(gray_frame, tpl, cv2.TM_CCOEFF_NORMED)
                _, max_val, _, max_loc = cv2.minMaxLoc(res)
                val = float(max_val)
                if not math.isnan(val) and val > best_t:
                    best_t = val
                    best_box = (int(max_loc[0]), int(max_loc[1]), side_w, side_h)
                    best_frac = frac

            for frac in (0.14, 0.18, 0.22, 0.27, 0.32, 0.38, 0.44, 0.50, 0.57, 0.64, 0.72, 0.80, 0.89, 0.96, 1.0):
                _try_frac(frac)
            if best_frac > 0 and best_t >= 0.25:
                for f2 in (best_frac - 0.035, best_frac - 0.02, best_frac + 0.02, best_frac + 0.035):
                    if 0.08 < f2 < 1.04:
                        _try_frac(f2)
            if best_box is None:
                continue
            x, y, bw, bh = best_box
            pad = int(round(max(bw, bh) * 0.05))
            x0 = max(0, x - pad)
            y0 = max(0, y - pad)
            x1 = min(fw, x + bw + pad)
            y1 = min(fh, y + bh + pad)
            crop_bgr = frame_small[y0:y1, x0:x1]
            try:
                crop_img = cv_bgr_to_pil(crop_bgr)
                fp = ImageFingerprint.from_pil(crop_img)
                h1, h2 = tv.fingerprint.hashes, fp.hashes
                p = _hamming_sim(h1["phash"], h2["phash"])
                d = _hamming_sim(h1["dhash"], h2["dhash"])
                a = _hamming_sim(h1["ahash"], h2["ahash"])
                w_ = _hamming_sim(h1["whash"], h2["whash"])
                hash_sim = 0.58 * p + 0.24 * d + 0.12 * a + 0.06 * w_
                color = float(np.dot(tv.fingerprint.color, fp.color))
            except Exception:
                p = d = a = w_ = hash_sim = color = 0.0
            combined = 0.68 * best_t + 0.24 * hash_sim + 0.08 * max(0.0, color) - float(tv.penalty)
            combined = float(min(1.0, max(0.0, combined)))
            gate_ok = bool(best_t >= 0.68 and hash_sim >= 0.60)
            ox0 = int(round(x0 / scale_frame))
            oy0 = int(round(y0 / scale_frame))
            ox1 = int(round(x1 / scale_frame))
            oy1 = int(round(y1 / scale_frame))
            mr = MatchResult(
                score=round(combined, 4),
                template=round(min(1.0, max(0.0, best_t)), 4),
                hash_sim=round(hash_sim, 4),
                phash=round(p, 4),
                dhash=round(d, 4),
                ahash=round(a, 4),
                whash=round(w_, 4),
                color=round(max(0.0, color), 4),
                feature=0.0,
                scale=round(best_frac, 3),
                bbox=[ox0, oy0, max(1, ox1 - ox0), max(1, oy1 - oy0)],
                mode="frame",
                notes="coarse" if fast else "refined",
                variant=tv.name,
                gate_ok=gate_ok,
            )
            if mr.score > overall.score:
                overall = mr
        return overall