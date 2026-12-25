"""Video frame extraction, ≥5fps frame scanning, screenshot & comparison helpers."""
from __future__ import annotations

import glob
import os
import select
import shutil
import subprocess
import tempfile
import threading
import time
from dataclasses import dataclass, asdict
from pathlib import Path
from typing import Callable, Optional

import cv2
import numpy as np
from PIL import Image, ImageDraw, ImageFont

from .matcher import TargetImage, MatchResult


def format_tc(seconds: Optional[float]) -> str:
    if seconds is None:
        return "00:00"
    total = int(max(0, round(float(seconds))))
    h, rem = divmod(total, 3600)
    m, s = divmod(rem, 60)
    if h:
        return f"{h:02d}:{m:02d}:{s:02d}"
    return f"{m:02d}:{s:02d}"


def format_file_tc(seconds: Optional[float]) -> str:
    return format_tc(seconds).replace(":", "-")


def save_frame_bgr(frame: np.ndarray, path: str | Path) -> bool:
    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    ext = p.suffix.lower() or ".jpg"
    params = [int(cv2.IMWRITE_JPEG_QUALITY), 94] if ext in (".jpg", ".jpeg") else []
    ok, buf = cv2.imencode(ext, frame, params)
    if not ok:
        return False
    p.write_bytes(buf.tobytes())
    return True


def probe_video(path: str | Path, ffprobe_bin: str = "ffprobe") -> dict:
    meta = {"duration": 0.0, "fps": 0.0, "width": 0, "height": 0, "has_audio": False}
    try:
        r = subprocess.run(
            [ffprobe_bin, "-v", "error", "-select_streams", "v:0", "-show_entries",
             "stream=width,height,r_frame_rate,duration:format=duration", "-of", "default=noprint_wrappers=1",
             str(path)],
            capture_output=True, text=True, timeout=15,
        )
        out = r.stdout or ""
        for line in out.splitlines():
            if "=" not in line:
                continue
            k, v = line.split("=", 1)
            if k == "width":
                meta["width"] = int(float(v or 0))
            elif k == "height":
                meta["height"] = int(float(v or 0))
            elif k == "r_frame_rate" and "/" in v:
                a, b = v.split("/", 1)
                meta["fps"] = float(a) / max(1.0, float(b))
            elif k == "duration":
                try:
                    meta["duration"] = float(v)
                except Exception:
                    pass
    except Exception:
        pass
    if not meta["duration"] or not meta["fps"]:
        try:
            cap = cv2.VideoCapture(str(path))
            if cap.isOpened():
                if not meta["fps"]:
                    meta["fps"] = cap.get(cv2.CAP_PROP_FPS) or 0.0
                if not meta["duration"]:
                    n = cap.get(cv2.CAP_PROP_FRAME_COUNT) or 0
                    meta["duration"] = n / meta["fps"] if meta["fps"] else 0.0
                cap.release()
        except Exception:
            pass
    return meta


@dataclass
class VideoScanResult:
    ok: bool = False
    skipped: bool = False
    reason: str = ""
    score: float = 0.0
    best_time: float = 0.0
    duration: float = 0.0
    fps: float = 0.0
    sampled_fps: float = 0.0
    frames_scanned: int = 0
    refined: bool = False
    hit: bool = False
    suspect: bool = False
    match: Optional[dict] = None
    best_frame_path: str = ""
    frames_compared: int = 0
    coarse_gate: float = 0.0
    windows: list = None

    def to_dict(self) -> dict:
        return asdict(self)


def _choose_step(fps: float, target_fps: float) -> int:
    if not fps or fps <= 0:
        return 1
    target_fps = max(5.0, float(target_fps))
    if fps <= target_fps:
        return 1
    # floor division guarantees effective sampled fps >= target_fps
    return max(1, int(fps / target_fps))


def scan_video_file(
    target: TargetImage,
    video_path: str | Path,
    *,
    threshold: float = 0.85,
    frame_fps: float = 5.0,
    suspect_margin: float = 0.10,
    max_seconds: float = 600.0,
    max_frames: int = 6000,
    cancel_event: Optional[threading.Event] = None,
    progress_cb: Optional[Callable[[dict], None]] = None,
    best_frame_tmp: Optional[str | Path] = None,
    ffmpeg_bin: str = "ffmpeg",
) -> VideoScanResult:
    """Coarse scan at >=5fps, then full native-frame refinement around the best window."""
    video_path = str(video_path)
    result = VideoScanResult()
    meta = probe_video(video_path)
    fps = float(meta.get("fps") or 0.0)
    duration = float(meta.get("duration") or 0.0)
    result.fps = fps
    result.duration = duration

    cap = cv2.VideoCapture(video_path)
    if not cap.isOpened():
        cap.release()
        return _scan_video_ffmpeg(
            target, video_path, threshold=threshold, frame_fps=frame_fps, suspect_margin=suspect_margin,
            max_seconds=max_seconds, max_frames=max_frames, cancel_event=cancel_event,
            progress_cb=progress_cb, best_frame_tmp=best_frame_tmp, ffmpeg_bin=ffmpeg_bin,
        )
    if not fps or fps <= 0:
        fps = cap.get(cv2.CAP_PROP_FPS) or 25.0
    if not duration or duration <= 0:
        n_frames = cap.get(cv2.CAP_PROP_FRAME_COUNT) or 0
        duration = n_frames / fps if fps else 0.0
    result.fps = fps
    result.duration = duration

    frame_fps = max(5.0, float(frame_fps))
    step = _choose_step(fps, frame_fps)
    effective_fps = fps / step if step else fps
    result.sampled_fps = round(effective_fps, 3)

    max_idx_by_time = int(max_seconds * fps) if max_seconds and max_seconds > 0 else None
    suspect_threshold = max(0.0, threshold - suspect_margin)

    best = MatchResult(0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, mode="frame")
    best_time = 0.0
    best_frame = None
    idx = 0
    scanned = 0
    compared = 0
    coarse_gate = max(0.30, min(0.60, threshold - 0.47))
    result.coarse_gate = round(coarse_gate, 3)
    last_report = time.time()

    while True:
        if cancel_event is not None and cancel_event.is_set():
            cap.release()
            result.reason = "cancelled"
            result.skipped = True
            return result
        if max_idx_by_time is not None and idx > max_idx_by_time:
            break
        if max_frames and scanned >= max_frames:
            result.reason = "达到最大抽帧数"
            break
        ok, frame = cap.read()
        if not ok:
            break
        if idx % step == 0:
            scanned += 1
            coarse = target.coarse_frame_score(frame)
            if coarse >= coarse_gate:
                compared += 1
                mr = target.compare_frame_bgr(frame, fast=True)
                if mr.score > best.score:
                    best = mr
                    best_time = idx / fps
                    best_frame = frame.copy()
            if progress_cb and time.time() - last_report > 1.0:
                last_report = time.time()
                progress_cb({"frames_scanned": scanned, "current_time": idx / fps, "best_score": best.score,
                             "duration": duration})
        idx += 1
    cap.release()
    result.frames_scanned = scanned
    result.frames_compared = compared

    # Second pass: native-frame refinement around coarse peak
    if best_frame is not None and best.score >= suspect_threshold and not result.reason == "cancelled":
        start = max(0, int((best_time - 2.0) * fps))
        end = min(int(duration * fps) if duration else start + int(4 * fps), int((best_time + 2.0) * fps))
        if max_idx_by_time is not None:
            end = min(end, max_idx_by_time)
        cap = cv2.VideoCapture(video_path)
        if cap.isOpened():
            cap.set(cv2.CAP_PROP_POS_FRAMES, start)
            i = start
            while i <= end:
                if cancel_event is not None and cancel_event.is_set():
                    cap.release()
                    result.reason = "cancelled"
                    result.skipped = True
                    return result
                ok, frame = cap.read()
                if not ok:
                    break
                if i % step != 0 or abs(i - int(best_time * fps)) <= max(step, 2):
                    mr = target.compare_frame_bgr(frame, fast=False)
                    result.frames_scanned += 1
                    if mr.score > best.score:
                        best = mr
                        best_time = i / fps
                        best_frame = frame.copy()
                i += 1
            cap.release()
            result.refined = True

    result.ok = True
    result.score = round(float(best.score), 4)
    result.best_time = round(float(best_time), 3)
    result.match = best.to_dict()
    result.hit = bool(result.score >= threshold and best.gate_ok)
    result.suspect = (not result.hit) and result.score >= suspect_threshold
    if best_frame is not None and (result.hit or result.suspect):
        out = Path(best_frame_tmp) if best_frame_tmp else None
        if out is not None:
            out.parent.mkdir(parents=True, exist_ok=True)
            if save_frame_bgr(best_frame, out):
                result.best_frame_path = str(out)
    return result


def _scan_video_ffmpeg(
    target: TargetImage,
    video_path: str,
    *,
    threshold: float,
    frame_fps: float,
    suspect_margin: float,
    max_seconds: float,
    max_frames: int,
    cancel_event: Optional[threading.Event],
    progress_cb: Optional[Callable[[dict], None]],
    best_frame_tmp: Optional[str | Path],
    ffmpeg_bin: str,
) -> VideoScanResult:
    """Fallback using ffmpeg's fps filter when OpenCV cannot decode the container."""
    result = VideoScanResult()
    meta = probe_video(video_path)
    fps = float(meta.get("fps") or 25.0)
    duration = float(meta.get("duration") or 0.0)
    frame_fps = max(5.0, float(frame_fps))
    result.fps = fps
    result.duration = duration
    result.sampled_fps = frame_fps
    tmpdir = tempfile.mkdtemp(prefix="pictrace_ff_")
    try:
        limit_args = ["-t", str(max_seconds)] if max_seconds and max_seconds > 0 else []
        pattern = str(Path(tmpdir) / "f_%06d.jpg")
        cmd = [ffmpeg_bin, "-hide_banner", "-loglevel", "error", "-i", video_path, *limit_args,
               "-vf", f"fps={frame_fps}", "-q:v", "2", pattern]
        proc = subprocess.run(cmd, capture_output=True, timeout=max(30, int((max_seconds or 600) + 60)))
        if proc.returncode != 0:
            result.reason = f"ffmpeg 抽帧失败: {(proc.stderr or b'')[:200]!r}"
            return result
        files = sorted(glob.glob(str(Path(tmpdir) / "f_*.jpg")))
        if max_frames:
            files = files[:max_frames]
        best = MatchResult(0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, mode="frame")
        best_time = 0.0
        best_frame = None
        for i, fn in enumerate(files):
            if cancel_event is not None and cancel_event.is_set():
                result.reason = "cancelled"
                result.skipped = True
                return result
            frame = cv2.imread(fn)
            if frame is None:
                continue
            if target.coarse_frame_score(frame) >= max(0.30, min(0.60, threshold - 0.47)):
                result.frames_compared += 1
                mr = target.compare_frame_bgr(frame, fast=True)
                if mr.score > best.score:
                    best = mr
                    best_time = i / frame_fps
                    best_frame = frame.copy()
            if progress_cb and i % 10 == 0:
                progress_cb({"frames_scanned": i + 1, "current_time": best_time, "best_score": best.score,
                             "duration": duration})
        result.frames_scanned = len(files)
        result.ok = True
        result.score = round(float(best.score), 4)
        result.best_time = round(float(best_time), 3)
        result.match = best.to_dict()
        result.hit = bool(result.score >= threshold and best.gate_ok)
        result.suspect = (not result.hit) and result.score >= max(0.0, threshold - suspect_margin)
        if best_frame is not None and (result.hit or result.suspect) and best_frame_tmp:
            Path(best_frame_tmp).parent.mkdir(parents=True, exist_ok=True)
            if save_frame_bgr(best_frame, best_frame_tmp):
                result.best_frame_path = str(best_frame_tmp)
        return result
    except subprocess.TimeoutExpired:
        result.reason = "ffmpeg 抽帧超时"
        return result
    except Exception as exc:
        result.reason = f"视频扫描失败: {exc}"
        return result
    finally:
        shutil.rmtree(tmpdir, ignore_errors=True)


def _ffmpeg_frame_iter(url: str, headers: dict, start: float, dur: float, fps: float,
                       ffmpeg_bin: str = "ffmpeg", cancel_event: Optional[threading.Event] = None,
                       width: int = 320, height: int = 180, stall_timeout: float = 40.0):
    """Yield BGR frames from a remote stream window via ffmpeg rawvideo (no full download)."""
    frame_bytes = width * height * 3
    cmd = [ffmpeg_bin, "-hide_banner", "-loglevel", "error", "-nostdin"]
    hdrs = dict(headers or {})
    ua = hdrs.pop("User-Agent", None) or hdrs.pop("user-agent", None)
    ref = hdrs.pop("Referer", None) or hdrs.pop("referer", None)
    if ua:
        cmd += ["-user_agent", str(ua)]
    if ref:
        cmd += ["-referer", str(ref)]
    if hdrs:
        cmd += ["-headers", "".join(f"{k}: {v}\r\n" for k, v in hdrs.items() if v)]
    cmd += ["-ss", f"{max(0.0, start):.3f}", "-i", url, "-t", f"{max(0.5, dur):.3f}",
            "-vf", f"fps={max(1.0, float(fps))},scale={width}:{height}", "-pix_fmt", "bgr24",
            "-f", "rawvideo", "-"]
    proc = None
    try:
        proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, bufsize=0)
        fd = proc.stdout.fileno()
        buf = bytearray()
        idle_since = time.monotonic()
        max_total = max(20.0, dur * 0.75 + 30.0)
        started = time.monotonic()
        while True:
            if cancel_event is not None and cancel_event.is_set():
                break
            if time.monotonic() - started > max_total or time.monotonic() - idle_since > stall_timeout:
                break
            r, _, _ = select.select([fd], [], [], 0.25)
            if not r:
                if proc.poll() is not None:
                    break
                continue
            chunk = os.read(fd, frame_bytes - len(buf))
            if not chunk:
                break
            buf.extend(chunk)
            idle_since = time.monotonic()
            if len(buf) >= frame_bytes:
                frame = np.frombuffer(bytes(buf[:frame_bytes]), dtype=np.uint8).reshape(height, width, 3).copy()
                del buf[:frame_bytes]
                yield frame
    finally:
        if proc is not None:
            try:
                if proc.poll() is None:
                    proc.kill()
                proc.wait(timeout=5)
            except Exception:
                pass
            try:
                if proc.stdout:
                    proc.stdout.close()
            except Exception:
                pass


def scan_video_url_windows(
    target: TargetImage,
    url: str,
    headers: dict,
    windows: list,
    *,
    threshold: float = 0.85,
    frame_fps: float = 5.0,
    suspect_margin: float = 0.10,
    duration: float = 0.0,
    cancel_event: Optional[threading.Event] = None,
    progress_cb: Optional[Callable[[dict], None]] = None,
    best_frame_tmp: Optional[str | Path] = None,
    ffmpeg_bin: str = "ffmpeg",
) -> VideoScanResult:
    """Scan selected [start, end] windows of a remote video at >=5fps via ffmpeg.

    Coarse gate runs on every sampled frame; frames passing the gate get full multi-ROI
    scoring; the best suspect/hit is then refined at native-ish 25fps around its peak.
    """
    result = VideoScanResult(ok=True, duration=float(duration or 0.0), sampled_fps=float(max(5.0, frame_fps)))
    frame_fps = max(5.0, float(frame_fps))
    suspect_threshold = max(0.0, threshold - suspect_margin)
    coarse_gate = max(0.30, min(0.60, threshold - 0.47))
    result.coarse_gate = round(coarse_gate, 3)
    result.windows = [[round(float(a), 2), round(float(b), 2)] for a, b in windows]
    best = MatchResult(0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, mode="frame", gate_ok=False)
    best_time = 0.0
    best_frame = None
    scanned = 0
    compared = 0
    total_span = sum(max(0.1, float(b) - float(a)) for a, b in windows) or 1.0
    elapsed_span = 0.0
    last_report = time.time()

    for start, end in windows:
        if cancel_event is not None and cancel_event.is_set():
            result.reason = "cancelled"
            result.skipped = True
            return result
        start, end = max(0.0, float(start)), max(0.0, float(end))
        if end - start < 0.2:
            continue
        if duration and start >= duration:
            continue
        if duration:
            end = min(end, duration)
        i = 0
        for frame in _ffmpeg_frame_iter(url, headers, start, end - start, frame_fps, ffmpeg_bin,
                                        cancel_event=cancel_event):
            t = start + i / frame_fps
            i += 1
            scanned += 1
            coarse = target.coarse_frame_score(frame)
            if coarse >= coarse_gate:
                compared += 1
                mr = target.compare_frame_bgr(frame, fast=True)
                if mr.score > best.score:
                    best = mr
                    best_time = t
                    best_frame = frame.copy()
            if progress_cb and time.time() - last_report > 1.0:
                last_report = time.time()
                progress_cb({"frames_scanned": scanned, "current_time": t, "best_score": best.score,
                             "duration": duration or max(b for _, b in windows)})
        elapsed_span += max(0.1, float(end) - float(start))

    result.frames_scanned = scanned
    result.frames_compared = compared

    # Refinement: 25fps around peak, full scoring on every frame
    if best_frame is not None and best.score >= suspect_threshold and not (
            cancel_event is not None and cancel_event.is_set()):
        rs = max(0.0, best_time - 2.5)
        re_ = best_time + 2.5
        if duration:
            re_ = min(re_, duration)
        if re_ - rs >= 0.2:
            for frame in _ffmpeg_frame_iter(url, headers, rs, re_ - rs, 25.0, ffmpeg_bin,
                                            cancel_event=cancel_event):
                result.frames_scanned += 1
                mr = target.compare_frame_bgr(frame, fast=False)
                result.frames_compared += 1
                t = rs + (result.frames_scanned - scanned - 1) / 25.0
                if mr.score > best.score:
                    best = mr
                    best_time = t
                    best_frame = frame.copy()
            result.refined = True

    result.score = round(float(best.score), 4)
    result.best_time = round(float(best_time), 3)
    result.match = best.to_dict()
    result.hit = bool(result.score >= threshold and best.gate_ok)
    result.suspect = (not result.hit) and result.score >= suspect_threshold
    if best_frame is not None and best_frame_tmp:
        Path(best_frame_tmp).parent.mkdir(parents=True, exist_ok=True)
        if save_frame_bgr(best_frame, best_frame_tmp):
            result.best_frame_path = str(best_frame_tmp)
    return result


def _load_font(size: int):
    for font_path in (
        "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
        "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
        "/usr/share/fonts/truetype/liberation/LiberationSans-Bold.ttf",
    ):
        if os.path.exists(font_path):
            try:
                return ImageFont.truetype(font_path, size)
            except Exception:
                pass
    return ImageFont.load_default()


def _fit_paste(canvas: Image.Image, img_path: str | Path, box: tuple[int, int, int, int],
               border_color: tuple[int, int, int]) -> None:
    x, y, w, h = box
    try:
        img = Image.open(img_path)
        img = img.convert("RGB")
    except Exception:
        draw = ImageDraw.Draw(canvas)
        draw.rectangle([x, y, x + w, y + h], fill=(26, 34, 52), outline=border_color, width=3)
        draw.text((x + 16, y + 16), "IMAGE UNAVAILABLE", fill=(180, 190, 210), font=_load_font(20))
        return
    img.thumbnail((w, h), Image.Resampling.LANCZOS)
    px = x + (w - img.width) // 2
    py = y + (h - img.height) // 2
    canvas.paste(img, (px, py))
    draw = ImageDraw.Draw(canvas)
    draw.rectangle([px - 3, py - 3, px + img.width + 3, py + img.height + 3], outline=border_color, width=3)


def make_comparison_sheet(
    target_path: str | Path,
    candidate_path: Optional[str | Path],
    out_path: str | Path,
    *,
    target_label: str = "TARGET",
    candidate_label: str = "CANDIDATE",
    score_text: str = "",
) -> Optional[str]:
    """Create a dark side-by-side evidence image (target | candidate)."""
    try:
        width, height = 1440, 660
        canvas = Image.new("RGB", (width, height), (11, 16, 32))
        draw = ImageDraw.Draw(canvas)
        font_title = _load_font(26)
        font_small = _load_font(18)
        draw.text((28, 18), target_label[:80], fill=(160, 176, 205), font=font_small)
        draw.text((740, 18), candidate_label[:80], fill=(160, 176, 205), font=font_small)
        _fit_paste(canvas, target_path, (28, 58, 680, 510), (56, 224, 196))
        if candidate_path and os.path.exists(str(candidate_path)):
            _fit_paste(canvas, candidate_path, (740, 58, 672, 510), (167, 139, 250))
        else:
            draw.rectangle([740, 58, 740 + 672, 58 + 510], fill=(26, 34, 52), outline=(167, 139, 250), width=3)
        draw.text((28, 590), score_text[:160] or "PictTrace evidence sheet", fill=(232, 238, 250), font=font_title)
        footer = "Strict match: template + perceptual hash + colour histogram"
        draw.text((28, 628), footer, fill=(110, 125, 155), font=font_small)
        out = Path(out_path)
        out.parent.mkdir(parents=True, exist_ok=True)
        if out.suffix.lower() in (".jpg", ".jpeg"):
            canvas.save(out, quality=92)
        else:
            canvas.save(out)
        return str(out)
    except Exception:
        return None


def yt_dlp_available() -> bool:
    try:
        import yt_dlp  # noqa: F401
        return True
    except Exception:
        return False


def download_video_ytdlp(
    page_or_video_url: str,
    dest_dir: str | Path,
    *,
    max_mb: int = 250,
    timeout: int = 120,
    headers: Optional[dict] = None,
    cookie_header: str = "",
) -> Optional[Path]:
    try:
        import yt_dlp
    except Exception:
        return None
    dest_dir = Path(dest_dir)
    dest_dir.mkdir(parents=True, exist_ok=True)
    outtmpl = str(dest_dir / "source.%(ext)s")
    http_headers = dict(headers or {})
    if cookie_header:
        http_headers.setdefault("Cookie", cookie_header)
    opts = {
        "outtmpl": outtmpl,
        "format": "bv*[height<=720][ext=mp4]+ba[ext=m4a]/b[height<=720][ext=mp4]/bv*[height<=720]+ba/b[height<=720]/b",
        "merge_output_format": "mp4",
        "quiet": True,
        "no_warnings": True,
        "noplaylist": True,
        "socket_timeout": min(max(15, timeout), 120),
        "retries": 2,
        "fragment_retries": 2,
        "max_filesize": int(max_mb) * 1024 * 1024,
        "http_headers": http_headers,
        "overwrites": True,
        "nocheckcertificate": True,
    }
    try:
        with yt_dlp.YoutubeDL(opts) as ydl:
            ydl.extract_info(page_or_video_url, download=True)
        candidates = [p for p in dest_dir.glob("source.*") if p.stat().st_size > 1000]
        if candidates:
            return max(candidates, key=lambda p: p.stat().st_size)
    except Exception:
        return None
    return None