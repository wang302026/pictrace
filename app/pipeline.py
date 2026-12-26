"""Task orchestration: adapters → downloads → strict matching → video frame scan → reports."""
from __future__ import annotations

import copy
import io
import os
import re
import threading
import time
import traceback
import uuid
from concurrent.futures import ThreadPoolExecutor, as_completed, wait, FIRST_COMPLETED
from pathlib import Path
from typing import Any, Optional

from PIL import Image

from .adapters import get_adapters, ADAPTERS
from .adapters.base import BaseAdapter, Candidate, SearchContext, TaskCancelled
from .adapters.http_client import HttpClient, HttpError
from .config import AppConfig
from .db import Database
from .keywords import build_queries, generate_vision_keywords, normalize_options, split_keywords, vision_available
from .matcher import TargetImage, load_pil_image
from .ocr import analyze_image, resolve_latin_tokens
from .media import (
    download_video_ytdlp, format_tc, format_file_tc, make_comparison_sheet, probe_video,
    scan_video_file, scan_video_url_windows, yt_dlp_available,
)
from .reporting import generate_reports, label
from .security import sanitize_component

EXT_BY_FORMAT = {"JPEG": ".jpg", "JPG": ".jpg", "PNG": ".png", "WEBP": ".webp", "GIF": ".gif", "BMP": ".bmp"}


def _ext_for_bytes(data: bytes) -> str:
    try:
        img = Image.open(io.BytesIO(data))
        return EXT_BY_FORMAT.get((img.format or "JPEG").upper(), ".jpg")
    except Exception:
        return ".jpg"


def _rel(path: Path, base: Path) -> str:
    try:
        return path.resolve().relative_to(base.resolve()).as_posix()
    except Exception:
        return str(path)


class Pipeline:
    def __init__(self, db: Database, config: AppConfig):
        self.db = db
        self.config = config

    def _log(self, task_id: str, level: str, msg: str, **data: Any) -> None:
        self.db.add_log(task_id, level, msg, data)

    def _set_stats(self, task_id: str, stats: dict) -> None:
        self.db.update_task(task_id, stats=stats)

    def run(self, task_id: str, cancel_event: threading.Event) -> str:
        task = self.db.get_task(task_id)
        if not task:
            return "failed"
        settings = self.db.get_settings(masked=False)
        options = normalize_options(task.get("options") or {}, settings)
        # preserve custom runtime keys that normalize_options keeps (keywords, enabled_platforms...)
        for k in ("keywords", "description", "tags"):
            if k in (task.get("options") or {}) and k not in options:
                options[k] = task["options"][k]
        # ensure defaults if retry came from an older options payload
        if "enabled_platforms" not in options:
            options["enabled_platforms"] = (task.get("options") or {}).get("enabled_platforms")
        stats: dict = {
            "channels": [],
            "platform_errors": {},
            "keywords": [],
            "images_checked": 0,
            "images_failed": 0,
            "candidates_total": 0,
            "verified_hits": 0,
            "suspects": 0,
            "videos_found": 0,
            "videos_scanned": 0,
            "video_frames": 0,
            "video_hits": 0,
            "video_suspects": 0,
            "video_skipped": 0,
            "top_score": 0.0,
            "started_at": time.time(),
        }
        http = HttpClient(settings, allow_private=self.config.allow_private_urls)
        cancelled = False
        try:
            self.db.update_task(task_id, progress=2, stage="读取目标图")
            target = TargetImage(task["image_path"])
            image_bytes = Path(task["image_path"]).read_bytes()
            meta = target.info()
            self.db.update_task(task_id, image_meta=meta)
            self._log(task_id, "info", f"目标图加载完成：{meta['width']}×{meta['height']}，pHash={meta['hashes']['phash']}",
                      hashes=meta["hashes"])

            # ---------------- automatic image-only analysis (OCR → clues → recovered names)
            self.db.update_task(task_id, progress=3, stage="自动识图：OCR 提取画面文字线索")
            ocr_info = analyze_image(
                task["image_path"],
                log=lambda lvl, m, **kw: self._log(task_id, lvl, m, **kw),
            )
            corrections = resolve_latin_tokens(
                ocr_info.get("latin_tokens") or [], http,
                log=lambda lvl, m, **kw: self._log(task_id, lvl, m, **kw),
            )
            ocr_info["corrections"] = [{"original": a, "resolved": b} for a, b in corrections]
            meta["ocr"] = {
                "engine": ocr_info.get("engine", ""),
                "text": ocr_info.get("text", ""),
                "lines": [l.get("text", "") for l in (ocr_info.get("lines") or [])][:12],
                "platform_hints": ocr_info.get("platform_hints") or [],
                "latin_tokens": ocr_info.get("latin_tokens") or [],
                "cn_keywords": ocr_info.get("cn_keywords") or [],
                "queries": ocr_info.get("queries") or [],
                "corrections": ocr_info.get("corrections") or [],
                "error": ocr_info.get("error", ""),
            }
            self.db.update_task(task_id, image_meta=meta)
            stats["ocr"] = meta["ocr"]

            settings_for_queries = dict(settings)
            explicit_queries = build_queries(
                {**options, "use_default_keywords": False}, settings_for_queries
            )
            auto_queries: list[str] = [b for _, b in corrections]
            auto_queries.extend(ocr_info.get("queries") or [])
            queries = list(dict.fromkeys([*explicit_queries, *auto_queries]))
            if not queries and options.get("use_default_keywords", True):
                queries = split_keywords(settings.get("default_keywords", ""))[:16]
                self._log(task_id, "info", "画面未识别到文字线索且未配置视觉模型，回退到默认审美/题材关键词包")
            if vision_available(settings):
                self.db.update_task(task_id, progress=4, stage="视觉模型生成关键词")
                self._log(task_id, "info", "调用视觉模型分析图片并生成检索关键词…")
                vk = generate_vision_keywords(
                    task["image_path"], settings,
                    log=lambda lvl, m, **kw: self._log(task_id, lvl, m, **kw),
                )
                queries = list(dict.fromkeys(vk + queries))[:32]
                stats["vision_keywords"] = len(vk)
            queries = queries[:32]
            stats["keywords"] = queries
            stats["query_sources"] = {
                "user": explicit_queries, "ocr": auto_queries, "vision": int(stats.get("vision_keywords") or 0)
            }
            self._log(task_id, "info", f"共准备 {len(queries)} 条检索词：{' / '.join(queries[:10])}{'…' if len(queries) > 10 else ''}")

            enabled_ids = options.get("enabled_platforms")
            adapters, unknown = get_adapters(enabled_ids)
            if unknown:
                self._log(task_id, "warning", f"忽略未知平台：{', '.join(unknown)}")
            if not adapters:
                self._log(task_id, "warning", "未选择任何可用平台；任务将直接生成空报告。")
            channels_meta = []
            for a in adapters:
                channels_meta.append({"id": a.id, "name": a.name, "status": "pending", "candidates": 0,
                                      "checked": 0, "best": 0.0, "hits": 0, "error": "", "videos_checked": 0})
            stats["channels"] = channels_meta
            self._set_stats(task_id, stats)
            self._log(task_id, "info",
                      f"启动 {len(adapters)} 个平台通道：{'、'.join(a.name for a in adapters) or '无'}；"
                      f"阈值={options['threshold']}，视频抽帧={options['video_fps']}fps")

            def make_ctx(adapter: BaseAdapter) -> SearchContext:
                return SearchContext(
                    config=self.config, db=self.db, task_id=task_id, target=target,
                    image_path=Path(task["image_path"]), image_bytes=image_bytes,
                    image_url=task.get("image_url") or "", options=options, settings=settings,
                    queries=queries, booru_tags=list(options.get("booru_tags") or []),
                    http=http, cancel_event=cancel_event,
                )

            def run_adapter(adapter: BaseAdapter) -> dict:
                if cancel_event.is_set():
                    return {"adapter": adapter, "cancelled": True}
                ok, reason = adapter.availability(settings)
                if not ok:
                    return {"adapter": adapter, "skipped": reason, "candidates": []}
                ctx = make_ctx(adapter)
                if settings.get(adapter.cookie_setting) or adapter.cookie_setting:
                    pass
                try:
                    ctx.log("info", f"开始通道：{adapter.name}")
                    cands = adapter.search(ctx) or []
                    return {"adapter": adapter, "candidates": cands}
                except TaskCancelled:
                    return {"adapter": adapter, "cancelled": True}
                except Exception as exc:
                    ctx.log("error", f"[{adapter.name}] 通道异常: {type(exc).__name__}: {str(exc)[:180]}")
                    return {"adapter": adapter, "error": f"{type(exc).__name__}: {str(exc)[:200]}", "candidates": []}

            adapter_pool = ThreadPoolExecutor(max_workers=options["platform_concurrency"], thread_name_prefix="adapters")
            futures = {adapter_pool.submit(run_adapter, a): a for a in adapters}
            pending = set(futures.keys())
            video_queue: list[tuple[BaseAdapter, Candidate, dict]] = []
            seen_keys: set[tuple] = set()
            seen_video_pages: set[tuple] = set()
            seen_video_keys: set[tuple] = set()
            adapters_completed = 0
            total_adapters = max(1, len(adapters))
            started_adapters = time.time()
            hard_timeout = options["adapter_timeout"] + 45.0

            def eval_image(adapter: BaseAdapter, cand: Candidate) -> dict:
                if cancel_event.is_set():
                    return {"cancelled": True}
                url = (cand.image_url or cand.thumb_url or "").strip()
                if not url:
                    return {"error": "empty image url"}
                headers = dict(cand.extra.get("headers") or {})
                referer = cand.extra.get("referer") or ""
                try:
                    data = http.download_bytes(
                        url, max_mb=min(float(options["max_download_mb"]), 60.0), headers=headers,
                        timeout=float(options["download_timeout"]), referer=referer, retries=1,
                    )
                    if len(data) < 256:
                        return {"error": "image too small"}
                    img = load_pil_image(data)
                    if img.width < 24 or img.height < 24:
                        return {"error": "image dimensions too small"}
                    # 超大壁纸/截图先等比缩到 2400px 内，避免单张比对卡住整条通道；
                    # 目标图通常 <= 1200px，多尺度模板搜索仍能覆盖缩小后的目标。
                    if max(img.size) > 2400:
                        img = img.copy()
                        img.thumbnail((2400, 2400), Image.Resampling.LANCZOS)
                    match = target.compare_image(img, fast=False)
                    return {"match": match, "bytes": data if match.score >= options["min_store_score"] else b""}
                except Exception as exc:
                    return {"error": f"{type(exc).__name__}: {str(exc)[:120]}"}

            def channel_entry(adapter_id: str) -> dict:
                for ch in stats["channels"]:
                    if ch["id"] == adapter_id:
                        return ch
                ch = {"id": adapter_id, "name": adapter_id, "status": "pending", "candidates": 0,
                      "checked": 0, "best": 0.0, "hits": 0, "error": "", "videos_checked": 0}
                stats["channels"].append(ch)
                return ch

            def process_image_results(adapter: BaseAdapter, candidates: list[Candidate], ch: dict) -> None:
                image_items = []
                for cand in candidates:
                    if cancel_event.is_set():
                        raise TaskCancelled()
                    key = cand.dedupe_key()
                    if key in seen_keys:
                        continue
                    seen_keys.add(key)
                    stats["candidates_total"] += 1
                    ch["candidates"] += 1
                    if cand.kind == "video":
                        if not options.get("video_enabled", True):
                            continue
                        vkey = (cand.platform, cand.page_url or cand.video_url)
                        if vkey in seen_video_keys:
                            continue
                        seen_video_keys.add(vkey)
                        video_queue.append((adapter, cand, options))
                    else:
                        image_items.append(cand)
                if not image_items:
                    return
                workers = max(1, min(options["download_concurrency"], 8))
                with ThreadPoolExecutor(max_workers=workers, thread_name_prefix="images") as pool:
                    fut_map = {pool.submit(eval_image, adapter, c): c for c in image_items}
                    for fut in as_completed(fut_map):
                        if cancel_event.is_set():
                            raise TaskCancelled()
                        cand = fut_map[fut]
                        try:
                            res = fut.result()
                        except Exception as exc:
                            res = {"error": f"{type(exc).__name__}: {str(exc)[:100]}"}
                        if res.get("cancelled"):
                            raise TaskCancelled()
                        if res.get("error"):
                            stats["images_failed"] += 1
                            ch.setdefault("_errors", 0)
                            if ch.get("_errors", 0) < 3:
                                self._log(task_id, "debug", f"[{label(adapter.id)}] 图片下载/解析失败: {res['error']}",
                                          url=(cand.image_url or "")[:200])
                                ch["_errors"] = ch.get("_errors", 0) + 1
                            continue
                        match = res["match"]
                        data = res.get("bytes") or b""
                        score = float(match.score)
                        stats["images_checked"] += 1
                        ch["checked"] += 1
                        if score > float(ch.get("best") or 0):
                            ch["best"] = round(score, 4)
                        if score > float(stats.get("top_score") or 0):
                            stats["top_score"] = round(score, 4)
                        threshold = float(options["threshold"])
                        suspect_threshold = max(0.0, threshold - float(options["suspect_margin"]))
                        status = "seen"
                        gate_ok = bool(getattr(match, "gate_ok", True))
                        if score >= threshold and gate_ok:
                            status = "verified"
                        elif score >= suspect_threshold:
                            status = "suspect"
                            if score >= threshold and not gate_ok:
                                self._log(task_id, "info",
                                          f"[{label(adapter.id)}] 综合分 {score:.4f} 达阈值但严格门控未通过"
                                          f"（template={match.template:.3f}, hash={match.hash_sim:.3f}），仅记为疑似")
                        if score < float(options["min_store_score"]):
                            continue
                        cid = uuid.uuid4().hex
                        ext = _ext_for_bytes(data)
                        safe_plat = sanitize_component(adapter.id, "platform", 24)
                        if status == "verified":
                            rel_local = f"hits/命中_{safe_plat}_{cid[:8]}{ext}"
                        elif status == "suspect":
                            rel_local = f"candidates/{task_id}/{cid}{ext}"
                        else:
                            rel_local = f"candidates/{task_id}/{cid}{ext}"
                        local_path = self.config.data_dir / rel_local
                        local_path.parent.mkdir(parents=True, exist_ok=True)
                        local_path.write_bytes(data)

                        enriched = cand
                        if status in ("verified", "suspect"):
                            try:
                                enriched = adapter.enrich_candidate(cand, make_ctx(adapter)) or cand
                            except Exception:
                                enriched = cand
                            # 搜狗/其他渠道命中的帖子实际落在堆糖时，用堆糖详情 API
                            # 回查真实作者与发布时间，渠道平台仍保留“从哪里搜到”的原值。
                            try:
                                url = enriched.page_url or ""
                                m = re.search(r"duitang\.com/blog/?(?:static)?/?\?(?:.*&)?id=(\d+)", url)
                                if adapter.id != "duitang" and m and "duitang" in ADAPTERS:
                                    dctx = make_ctx(ADAPTERS["duitang"])
                                    dc = copy.copy(enriched)
                                    dc.platform = "duitang"
                                    dc.external_id = m.group(1)
                                    dc.extra = {**(cand.extra or {}), "referer": "https://www.duitang.com/"}
                                    ed = ADAPTERS["duitang"].enrich_candidate(dc, dctx)
                                    if ed:
                                        enriched.author = ed.author or enriched.author
                                        enriched.title = enriched.title or ed.title
                                        enriched.published_at = enriched.published_at or ed.published_at
                                        merged = dict(ed.extra or {})
                                        merged.update(enriched.extra or {})
                                        merged["detail_enriched"] = True
                                        merged["via_platform"] = adapter.id
                                        enriched.extra = merged
                            except Exception:
                                pass
                        cand_dict = enriched.to_dict()
                        cand_dict["id"] = cid
                        subscores = match.to_dict()
                        compare_rel = ""
                        if status in ("verified", "suspect"):
                            compare_name = (
                                f"hits/命中_{safe_plat}_{cid[:8]}_对比.jpg" if status == "verified"
                                else f"candidates/{task_id}/{cid}_compare.jpg"
                            )
                            cmp_path = self.config.data_dir / compare_name
                            score_text = (f"score {score:.4f} | template {match.template:.3f} | pHash {match.phash:.3f} | "
                                          f"color {match.color:.3f} | threshold {threshold:.2f}")
                            make_comparison_sheet(
                                task["image_path"], local_path, cmp_path,
                                target_label=f"TARGET · {meta['hashes']['phash']}",
                                candidate_label=f"[{label(adapter.id)}] {(enriched.title or enriched.page_url or '')[:70]}",
                                score_text=score_text,
                            )
                            compare_rel = compare_name
                        db_path = compare_rel if status == "verified" else ""
                        stored = self.db.add_candidate(
                            task_id, cand_dict, score=score, subscores=subscores, status=status,
                            download_path=rel_local, screenshot_path=compare_rel, timestamp_sec=None,
                        )
                        if status == "verified":
                            stats["verified_hits"] += 1
                            ch["hits"] += 1
                            self.db.add_hit(
                                task_id, stored["id"], cand_dict, score=score, kind="image",
                                screenshot_path=compare_rel, local_path=rel_local, status="verified",
                            )
                            self._log(
                                task_id, "hit",
                                f"✅ 命中 [{label(adapter.id)}] {score:.4f} — {enriched.title or '无标题'} | 作者：{enriched.author or '未知'} | {enriched.page_url or ''} | 截图：{compare_rel}",
                                score=score, platform=adapter.id, page_url=enriched.page_url,
                                screenshot=compare_rel,
                            )
                        elif status == "suspect":
                            stats["suspects"] += 1
                            self._log(
                                task_id, "warning",
                                f"疑似/待验证 [{label(adapter.id)}] {score:.4f}（未达阈值 {threshold}）— {enriched.title or '无标题'} | {enriched.page_url or ''}",
                                score=score, platform=adapter.id, status="suspect",
                            )
                        else:
                            self._log(task_id, "debug",
                                      f"候选 [{label(adapter.id)}] {score:.4f} — {(enriched.title or '')[:60]}",
                                      score=score)
                        if int(stats["images_checked"]) % 5 == 0:
                            self._set_stats(task_id, stats)
                            guard_prog = 10 + (55 * max(0, adapters_completed - 1) / total_adapters)
                            frac = min(1.0, ch["checked"] / max(1, len(image_items)))
                            self.db.update_task(
                                task_id,
                                progress=round(min(65, guard_prog + 55 / total_adapters * frac * 0.9), 1),
                                stage=f"比对 {adapter.name}：已检查 {ch['checked']}/{len(image_items)} 张",
                            )

            # ---------------- adapter scheduling loop
            adapter_pool_error = None
            try:
                while pending and not cancel_event.is_set():
                    done, pending = wait(pending, timeout=1.0, return_when=FIRST_COMPLETED)
                    if not done:
                        if time.time() - started_adapters > hard_timeout:
                            self._log(task_id, "warning", f"通道搜索超过总时限 {hard_timeout:.0f}s，剩余通道标记超时并跳过")
                            for fut in list(pending):
                                a = futures[fut]
                                ch = channel_entry(a.id)
                                ch["status"] = "timeout"
                                ch["error"] = "超时"
                                stats["platform_errors"][a.id] = "超时"
                            pending.clear()
                        continue
                    for fut in done:
                        adapter = futures[fut]
                        ch = channel_entry(adapter.id)
                        adapters_completed += 1
                        try:
                            res = fut.result()
                        except Exception as exc:
                            res = {"error": f"{type(exc).__name__}: {str(exc)[:160]}", "candidates": []}
                        if res.get("cancelled") or cancel_event.is_set():
                            cancelled = True
                            break
                        if res.get("skipped"):
                            ch["status"] = "skipped"
                            ch["error"] = res["skipped"]
                            self._log(task_id, "warning", f"[{label(adapter.id)}] 已跳过：{res['skipped']}")
                        elif res.get("error"):
                            ch["status"] = "error"
                            ch["error"] = res["error"]
                            stats["platform_errors"][adapter.id] = res["error"]
                            self._log(task_id, "error", f"[{label(adapter.id)}] 执行失败：{res['error']}")
                        else:
                            ch["status"] = "done"
                            cands = res.get("candidates") or []
                            self._log(task_id, "info", f"[{label(adapter.id)}] 搜索返回 {len(cands)} 条候选（去重前）")
                            # Surface progress before the (potentially slow) download/matching batch.
                            guard_prog = 10 + (55 * max(0, adapters_completed - 1) / total_adapters)
                            self.db.update_task(task_id, progress=round(min(guard_prog + 2, 65), 1),
                                                stage=f"下载比对候选：{adapter.name}")
                            self._set_stats(task_id, stats)
                            process_image_results(adapter, cands, ch)
                        prog = 10 + (55 * adapters_completed / total_adapters)
                        self._set_stats(task_id, stats)
                        self.db.update_task(task_id, progress=round(min(prog, 65), 1),
                                            stage=f"平台检索 {adapters_completed}/{total_adapters}：{adapter.name}")
                if cancel_event.is_set():
                    cancelled = True
            finally:
                adapter_pool.shutdown(wait=False, cancel_futures=True)

            if cancelled or cancel_event.is_set():
                raise TaskCancelled()

            # ---------------- video phase
            if options.get("video_enabled", True) and video_queue:
                # Prioritize trace.moe / higher hint then keep original order; enforce per-platform/total caps
                video_queue.sort(key=lambda item: -(item[1].similarity_hint or 0.0))
                per_platform_count: dict[str, int] = {}
                selected_videos: list[tuple[BaseAdapter, Candidate]] = []
                for adapter, cand, _ in video_queue:
                    lim = int(options["video_max_candidates_per_platform"])
                    cnt = per_platform_count.get(adapter.id, 0)
                    if cnt >= lim:
                        continue
                    per_platform_count[adapter.id] = cnt + 1
                    selected_videos.append((adapter, cand))
                    if len(selected_videos) >= int(options["video_max_total"]):
                        break
                stats["videos_found"] = len(video_queue)
                self._set_stats(task_id, stats)
                self._log(task_id, "info",
                          f"发现 {len(video_queue)} 条视频候选，选取 {len(selected_videos)} 条进行下载与 "
                          f"≥{options['video_fps']}fps 抽帧逐帧比对")
                videos_done = 0
                total_videos = max(1, len(selected_videos))
                strong_clue_hit = False
                for adapter, cand in selected_videos:
                    if cancel_event.is_set():
                        cancelled = True
                        raise TaskCancelled()
                    # A danmaku/caption clue match (hint >= 0.9) is far stronger than generic
                    # uploader-name ordering.  Once such a candidate is verified, skip lower-priority
                    # author uploads instead of spending minutes scanning unrelated videos.
                    if strong_clue_hit:
                        self._log(task_id, "info",
                                  f"已由强线索候选锁定高置信命中，停止扫描其余视频候选：{cand.title or cand.page_url}")
                        break
                    ch = channel_entry(adapter.id)
                    base_prog = 66 + (26 * videos_done / total_videos)
                    self.db.update_task(task_id, progress=round(base_prog, 1),
                                        stage=f"视频逐帧比对 {videos_done + 1}/{total_videos}：{label(adapter.id)}")
                    self._log(task_id, "info",
                              f"扫描视频候选 [{label(adapter.id)}] {cand.title or cand.page_url}")
                    tmp_dir = self.config.videos_dir / task_id / uuid.uuid4().hex[:10]
                    tmp_dir.mkdir(parents=True, exist_ok=True)
                    try:
                        frame_tmp = self.config.frames_dir / task_id / f"{uuid.uuid4().hex}_best.jpg"
                        prog_state = {"last": 0.0}
                        duration_box = {"v": float(cand.extra.get("duration") or 0.0)}

                        def progress_cb(pdata: dict) -> None:
                            now = time.time()
                            if now - prog_state["last"] < 1.0:
                                return
                            prog_state["last"] = now
                            d = float(pdata.get("duration") or duration_box["v"] or 1.0) or 1.0
                            frac = min(1.0, float(pdata.get("current_time") or 0.0) / d)
                            p = base_prog + (26.0 / total_videos) * frac
                            self.db.update_task(task_id, progress=round(min(p, 93), 1),
                                                stage=f"逐帧比对 {label(adapter.id)} {format_tc(pdata.get('current_time') or 0)} / {format_tc(d)}")

                        vctx = make_ctx(adapter)
                        scan = None
                        remote_used = False
                        windows: list = []
                        dur_hint = duration_box["v"]
                        # Long videos (or known large duration): storyboard-guided remote window scan, no full download.
                        if hasattr(adapter, "suggest_scan_windows") and (dur_hint >= 300 or dur_hint <= 0):
                            try:
                                self.db.update_task(task_id, stage=f"Storyboard 预筛时间窗：{label(adapter.id)}")
                                windows = adapter.suggest_scan_windows(
                                    cand, vctx, target, limit=int(options.get("video_windows", 5)),
                                    half_span=float(options.get("video_window_span", 15.0)),
                                ) or []
                            except Exception as exc:
                                self._log(task_id, "warning", f"[{label(adapter.id)}] Storyboard 预筛异常: {type(exc).__name__}: {str(exc)[:100]}")
                                windows = []
                            if windows:
                                prepared = adapter.prepare_video(cand, vctx)
                                if prepared:
                                    resolved_url, download_headers = prepared
                                    dur_hint = float(cand.extra.get("duration") or dur_hint or 0.0)
                                    duration_box["v"] = dur_hint
                                    if not download_headers:
                                        download_headers = {"Referer": "https://www.bilibili.com/"}
                                    self.db.update_task(task_id, stage=f"远程抽帧比对时间窗：{label(adapter.id)}")
                                    self._log(
                                        task_id, "info",
                                        f"[{label(adapter.id)}] 使用 Storyboard 预筛的 {len(windows)} 个时间窗远程抽帧"
                                        f"（≥{options['video_fps']}fps），不下载整片：{cand.title or ''}",
                                    )
                                    scan = scan_video_url_windows(
                                        target, resolved_url, download_headers, windows,
                                        threshold=float(options["threshold"]), frame_fps=float(options["video_fps"]),
                                        suspect_margin=float(options["suspect_margin"]), duration=dur_hint,
                                        cancel_event=cancel_event, progress_cb=progress_cb,
                                        best_frame_tmp=frame_tmp, ffmpeg_bin=self.config.ffmpeg,
                                    )
                                    remote_used = True
                        if scan is None and dur_hint > float(options["video_max_seconds"]):
                            stats["videos_skipped"] += 1
                            ch["videos_checked"] = int(ch.get("videos_checked") or 0) + 1
                            self._log(task_id, "info",
                                      f"[{label(adapter.id)}] 视频时长 {dur_hint:.1f}s 超过上限 {options['video_max_seconds']}s，"
                                      f"且未得到可用时间窗，跳过下载：{cand.title or ''}")
                            continue
                        if scan is None:
                            video_path: Optional[Path] = None
                            resolved_url = ""
                            download_headers: dict = {}
                            prepared = adapter.prepare_video(cand, vctx)
                            if prepared:
                                resolved_url, download_headers = prepared
                            if resolved_url:
                                ext = Path(resolved_url.split("?")[0]).suffix.lower()
                                if ext not in (".mp4", ".webm", ".mkv", ".mov", ".flv", ".avi", ".m4v"):
                                    ext = ".mp4"
                                dest = tmp_dir / ("video" + ext)
                                try:
                                    video_path = http.download_to_file(
                                        resolved_url, dest, max_mb=float(options["max_video_mb"]),
                                        headers=download_headers or (cand.extra.get("headers") or {}),
                                        timeout=max(60.0, float(options["download_timeout"]) * 6),
                                        referer=cand.extra.get("referer") or "",
                                        cancel_event=cancel_event, retries=1,
                                    )
                                except Exception as exc:
                                    self._log(task_id, "warning", f"[{label(adapter.id)}] 视频直链下载失败: {type(exc).__name__}: {str(exc)[:100]}")
                                    video_path = None
                            if video_path is None and yt_dlp_available() and cand.page_url:
                                self._log(task_id, "info", f"[{label(adapter.id)}] 尝试 yt-dlp 下载视频…")
                                cookie_key = adapter.cookie_setting
                                cookie_val = settings.get(cookie_key, "") if cookie_key else ""
                                video_path = download_video_ytdlp(
                                    cand.page_url, tmp_dir, max_mb=int(options["max_video_mb"]), timeout=180,
                                    headers=download_headers or (cand.extra.get("headers") or {}),
                                    cookie_header=cookie_val if isinstance(cookie_val, str) else "",
                                )
                            if video_path is None:
                                stats["videos_scanned"] += 1
                                stats["video_skipped"] += 1
                                ch["videos_checked"] = int(ch.get("videos_checked") or 0) + 1
                                ch["status"] = "done"
                                self._log(task_id, "warning", f"[{label(adapter.id)}] 无法获得可下载视频流，跳过：{cand.title or cand.page_url}")
                                continue
                            meta_v = probe_video(video_path, self.config.ffprobe)
                            dur = float(meta_v.get("duration") or 0)
                            duration_box["v"] = dur
                            if dur > float(options["video_max_seconds"]):
                                stats["video_skipped"] += 1
                                self._log(task_id, "info",
                                          f"[{label(adapter.id)}] 视频时长 {dur:.1f}s 超过上限 {options['video_max_seconds']}s，跳过：{cand.title or ''}")
                                continue
                            scan = scan_video_file(
                                target, video_path, threshold=float(options["threshold"]),
                                frame_fps=float(options["video_fps"]), suspect_margin=float(options["suspect_margin"]),
                                max_seconds=float(options["video_max_seconds"]),
                                max_frames=int(options["video_max_frames"]), cancel_event=cancel_event,
                                progress_cb=progress_cb, best_frame_tmp=frame_tmp, ffmpeg_bin=self.config.ffmpeg,
                            )
                        if scan.reason == "cancelled":
                            raise TaskCancelled()
                        stats["videos_scanned"] += 1
                        stats["video_frames"] += int(scan.frames_scanned or 0)
                        ch["videos_checked"] = int(ch.get("videos_checked") or 0) + 1
                        score = float(scan.score or 0)
                        if score > float(ch.get("best") or 0):
                            ch["best"] = round(score, 4)
                        if score > float(stats.get("top_score") or 0):
                            stats["top_score"] = round(score, 4)
                        threshold = float(options["threshold"])
                        suspect_threshold = max(0.0, threshold - float(options["suspect_margin"]))
                        status = "verified" if scan.hit else ("suspect" if scan.suspect else "seen")
                        vid = sanitize_component(cand.external_id or cand.extra.get("aweme_id") or cand.extra.get("bvid") or cand.page_url[-24:], "video", 30)
                        safe_plat = sanitize_component(adapter.id, "platform", 24)
                        screenshot_rel = ""
                        if status in ("verified", "suspect") and scan.best_frame_path and os.path.exists(scan.best_frame_path):
                            if status == "verified":
                                fname = f"命中_{safe_plat}_{vid}_{format_file_tc(scan.best_time)}.png"
                                dest_rel = f"hits/{fname}"
                            else:
                                dest_rel = f"candidates/{task_id}/video_{safe_plat}_{vid}_{format_file_tc(scan.best_time)}.jpg"
                            dest = self.config.data_dir / dest_rel
                            dest.parent.mkdir(parents=True, exist_ok=True)
                            Path(scan.best_frame_path).replace(dest)
                            screenshot_rel = dest_rel
                        if frame_tmp.exists():
                            try:
                                frame_tmp.unlink()
                            except Exception:
                                pass
                        cand_dict = cand.to_dict()
                        cand_dict["id"] = uuid.uuid4().hex
                        subscores = dict(scan.match or {})
                        subscores["frames_scanned"] = int(scan.frames_scanned or 0)
                        subscores["frames_compared"] = int(scan.frames_compared or 0)
                        subscores["scanned_fps"] = float(scan.sampled_fps or 0)
                        subscores["remote_windows"] = "remote_window_scan" if remote_used else ""
                        if windows:
                            subscores["windows"] = windows
                        stored = self.db.add_candidate(
                            task_id, cand_dict, score=score, subscores=subscores, status=status,
                            download_path="", screenshot_path=screenshot_rel,
                            timestamp_sec=float(scan.best_time or 0),
                            duration_sec=float(scan.duration or dur or 0),
                        )
                        if status == "verified":
                            stats["verified_hits"] += 1
                            stats["video_hits"] += 1
                            ch["hits"] = int(ch.get("hits") or 0) + 1
                            if float(cand.similarity_hint or 0.0) >= 0.9:
                                strong_clue_hit = True
                            self.db.add_hit(
                                task_id, stored["id"], cand_dict, score=score, kind="video",
                                timestamp_sec=float(scan.best_time or 0),
                                screenshot_path=screenshot_rel, local_path="", status="verified",
                            )
                            sec = int(round(scan.best_time or 0))
                            vlink = cand.page_url or cand.video_url
                            self._log(
                                task_id, "hit",
                                f"🎬✅ 视频命中 [{label(adapter.id)}] {score:.4f} 于 {format_tc(scan.best_time)} — {cand.title or ''} | 作者：{cand.author or '未知'} | {vlink} | 截图：{screenshot_rel}",
                                score=score, platform=adapter.id, page_url=cand.page_url,
                                video_url=cand.video_url, timestamp_sec=scan.best_time,
                                timestamp=format_tc(scan.best_time), screenshot=screenshot_rel,
                            )
                        elif status == "suspect":
                            stats["suspects"] += 1
                            stats["video_suspects"] += 1
                            self._log(task_id, "warning",
                                      f"🎬 疑似/待验证视频 [{label(adapter.id)}] {score:.4f}（未达阈值 {threshold}）于 {format_tc(scan.best_time)} — {cand.title or ''} | {cand.page_url or ''}")
                        else:
                            self._log(task_id, "info",
                                      f"视频 [{label(adapter.id)}] 扫 {int(scan.frames_scanned or 0)} 帧、粗筛比对 "
                                      f"{int(scan.frames_compared or 0)} 帧，最高 {score:.4f} @ {format_tc(scan.best_time)} — {cand.title or ''}")
                    except TaskCancelled:
                        raise
                    except Exception as exc:
                        self._log(task_id, "warning", f"[{label(adapter.id)}] 视频处理失败: {type(exc).__name__}: {str(exc)[:160]}")
                        stats["videos_scanned"] += 1
                        stats["video_skipped"] += 1
                    finally:
                        shutil_rmtree_quiet(tmp_dir)
                        videos_done += 1
                        self._set_stats(task_id, stats)
                        self.db.update_task(task_id, progress=round(min(93, base_prog + 26 / total_videos), 1),
                                            stage=f"视频逐帧比对已完成 {videos_done}/{total_videos}")
            elif options.get("video_enabled", True) and not video_queue:
                self._log(task_id, "info", "本轮各通道未返回视频候选，跳过视频抽帧阶段。")

            if cancel_event.is_set():
                raise TaskCancelled()

            # ---------------- finalize
            self.db.update_task(task_id, progress=96, stage="生成报告")
            stats["elapsed"] = round(time.time() - float(stats.get("started_at") or time.time()), 1)
            stats["finished_at"] = time.time()
            for ch in stats["channels"]:
                ch.pop("_errors", None)
            self._set_stats(task_id, stats)
            # Mark completed before generating reports so Markdown/JSON show the final state.
            self.db.update_task(task_id, status="completed", progress=100, stage="生成报告",
                                finished_at=time.time(), stats=stats, error="")
            report_info = generate_reports(self.db, task_id, self.config.data_dir, settings)
            stats["report_md"] = report_info.get("md_rel")
            stats["report_json"] = report_info.get("json_rel")
            stats["log_appended"] = report_info.get("log_appended")
            self._set_stats(task_id, stats)
            if stats["verified_hits"]:
                conclusion = f"找到 {stats['verified_hits']} 条 ≥{options['threshold']} 的命中（图片+视频），另有 {stats['suspects']} 条疑似"
            elif stats["suspects"]:
                conclusion = f"未发现 ≥{options['threshold']} 的命中；有 {stats['suspects']} 条疑似/待验证"
            else:
                conclusion = "本轮无新发现（未发现 ≥阈值同图或同帧视频）"
            self._log(task_id, "info", f"任务完成：{conclusion}；耗时 {stats['elapsed']}s")
            self.db.update_task(task_id, status="completed", progress=100, stage="已完成",
                                finished_at=time.time(), stats=stats, error="")
            return "completed"

        except TaskCancelled:
            cancelled = True
            stats["elapsed"] = round(time.time() - float(stats.get("started_at") or time.time()), 1)
            stats["finished_at"] = time.time()
            for ch in stats["channels"]:
                ch.pop("_errors", None)
            try:
                self._log(task_id, "warning", "任务已取消，保留已发现的部分结果")
                self._set_stats(task_id, stats)
                report_settings = dict(settings)
                report_settings["auto_append_log"] = False
                report_info = generate_reports(self.db, task_id, self.config.data_dir, report_settings)
                stats["report_md"] = report_info.get("md_rel")
                stats["report_json"] = report_info.get("json_rel")
                self._set_stats(task_id, stats)
            except Exception:
                pass
            self.db.update_task(task_id, status="cancelled", stage="已取消", finished_at=time.time(),
                                stats=stats, error="")
            return "cancelled"
        except Exception as exc:
            tb = traceback.format_exc(limit=8)
            try:
                self._log(task_id, "error", f"任务异常终止: {type(exc).__name__}: {str(exc)[:200]}")
                stats["elapsed"] = round(time.time() - float(stats.get("started_at") or time.time()), 1)
                stats["finished_at"] = time.time()
                self._set_stats(task_id, stats)
                self.db.update_task(task_id, status="failed", stage="失败", finished_at=time.time(),
                                    stats=stats, error=f"{type(exc).__name__}: {str(exc)[:300]}")
            except Exception:
                pass
            return "failed"
        finally:
            http.close()


def shutil_rmtree_quiet(path: Path) -> None:
    try:
        import shutil
        shutil.rmtree(str(path), ignore_errors=True)
    except Exception:
        pass
