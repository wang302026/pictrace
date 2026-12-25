"""JSON / Markdown reports and append-only provenance log."""
from __future__ import annotations

import json
import os
import re
import time
from datetime import datetime
from pathlib import Path
from typing import Any

from .media import format_tc
from .security import sanitize_component

PLATFORM_LABELS = {
    "bilibili": "B站",
    "douyin": "抖音",
    "xiaohongshu": "小红书",
    "weibo": "微博",
    "duitang": "堆糖",
    "huaban": "花瓣",
    "sogou_images": "搜狗图片",
    "yandex_images": "Yandex 图片",
    "yandex_reverse": "Yandex 以图搜图",
    "saucenao": "SauceNAO",
    "iqdb": "IQDB",
    "ascii2d": "ascii2d",
    "trace_moe": "trace.moe",
    "baidu_reverse": "百度识图",
    "google_lens_api": "Google Lens",
    "bing_visual_api": "Bing Visual Search",
    "tineye_api": "TinEye",
    "pixiv": "Pixiv",
    "zhihu": "知乎",
    "tieba": "贴吧",
    "lofter": "Lofter",
    "pinterest": "Pinterest",
    "twitter": "X / Twitter",
    "reddit": "Reddit",
    "web": "网页",
    "web_dork": "Bing 站点检索",
    "bing_web": "Bing 全网检索",
    "yande_re": "yande.re",
    "konachan": "Konachan",
    "danbooru": "Danbooru",
    "gelbooru": "Gelbooru",
    "safebooru": "Safebooru",
    "zerochan": "Zerochan",
    "eshuushuu": "e-shuushuu",
    "youtube": "YouTube",
}


def label(platform: str) -> str:
    return PLATFORM_LABELS.get(platform, platform or "未知")


def _fmt_time(ts: Any) -> str:
    try:
        return datetime.fromtimestamp(float(ts)).strftime("%Y-%m-%d %H:%M:%S")
    except Exception:
        return ""


def _summary_line(task: dict, hits: list[dict], suspects: list[dict], stats: dict, channels: list[str]) -> str:
    if hits:
        return f"找到 {len(hits)} 条 ≥{task.get('options', {}).get('threshold', 0.85) or 0.85} 的命中，另有 {len(suspects)} 条疑似待验证"
    if suspects:
        return f"未发现 ≥阈值命中；发现 {len(suspects)} 条疑似/待验证（未达阈值）"
    return f"本轮无新发现（已检查：{'、'.join(channels) if channels else '无通道'}）"


def build_markdown(detail: dict, logs: list[dict] | None = None) -> str:
    task = detail["task"]
    options = task.get("options") or {}
    stats = task.get("stats") or {}
    hits = detail.get("hits") or []
    suspects = detail.get("suspects") or []
    videos = detail.get("videos") or []
    candidates = detail.get("candidates") or []
    # 命中表本身只存命中快照；检索词、搜索名次与作者补全信息在候选表里，
    # 报告渲染前按 candidate_id 回填，确保“在哪里找到”完整可复现。
    cand_by_id = {c.get("id"): c for c in candidates}
    merged_hits: list[dict] = []
    for h in hits:
        h = dict(h)
        c = cand_by_id.get(h.get("candidate_id"))
        if c:
            h["query"] = h.get("query") or c.get("query") or ""
            h["author"] = h.get("author") or c.get("author") or ""
            h["published_at"] = h.get("published_at") or c.get("published_at") or ""
            h.setdefault("extra", (c.get("raw") or {}).get("extra") or {})
            if not h.get("raw"):
                h["raw"] = c.get("raw") or {}
            if c.get("screenshot_path") and not h.get("screenshot_path"):
                h["screenshot_path"] = c["screenshot_path"]
        merged_hits.append(h)
    hits = merged_hits
    logs = logs if logs is not None else (detail.get("logs") or [])
    channels = stats.get("channels") or []
    channel_names = [label(c if isinstance(c, str) else c.get("id", "")) for c in channels]
    lines: list[str] = []
    lines.append(f"# 图片溯源报告：{task.get('title') or '未命名任务'}")
    lines.append("")
    lines.append(f"- **任务 ID**：`{task.get('id')}`")
    lines.append(f"- **状态**：{task.get('status')}　**进度**：{round(float(task.get('progress') or 0), 1)}%")
    lines.append(f"- **创建时间**：{_fmt_time(task.get('created_at'))}　**完成时间**：{_fmt_time(task.get('finished_at'))}")
    lines.append(f"- **阈值**：{options.get('threshold', 0.85)}　**疑似区间**：>{options.get('threshold', 0.85) - options.get('suspect_margin', 0.10):.3f} 且 <{options.get('threshold', 0.85)}")
    lines.append(f"- **抽帧设置**：{options.get('video_fps', 5.0)} fps（最低 5fps），单视频最长 {options.get('video_max_seconds', 600)} 秒")
    meta = task.get("image_meta") or {}
    if meta:
        lines.append(f"- **目标图指纹**：pHash `{(meta.get('hashes') or {}).get('phash', '')}`　dHash `{(meta.get('hashes') or {}).get('dhash', '')}`　尺寸 {meta.get('width')}×{meta.get('height')}")
    keys = stats.get("keywords") or []
    if keys:
        lines.append(f"- **自动构建的检索线索**：{'；'.join(keys[:20])}")
    ocr = meta.get("ocr") or {}
    if ocr and (ocr.get("text") or ocr.get("lines")):
        lines.append(f"- **自动 OCR 识别文字**：{' / '.join(ocr.get('lines') or [])[:300]}")
        if ocr.get("platform_hints"):
            lines.append(f"- **画面平台提示**：{'、'.join(ocr.get('platform_hints') or [])}")
        for corr in (ocr.get("corrections") or []):
            lines.append(f"- **OCR 名称纠错**：`{corr.get('original')}` → **`{corr.get('resolved')}`**")
    lines.append("")
    lines.append("## 结论")
    lines.append("")
    lines.append(f"**{_summary_line(task, hits, suspects, stats, channel_names)}**")
    if task.get("error"):
        lines.append("")
        lines.append(f"> 错误：{task.get('error')}")
    lines.append("")

    if hits:
        lines.append(f"## 命中结果（≥ {options.get('threshold', 0.85)}）")
        lines.append("")
        for idx, h in enumerate(hits, 1):
            lines.append(f"### 第 {idx} 名 · [{label(h.get('platform', ''))}] {h.get('title') or '无标题'} — 准确度 {float(h.get('score') or 0):.4f}")
            lines.append("")
            extra = (h.get("raw") or {}).get("extra") or h.get("extra") or {}
            where = f"平台「{label(h.get('platform', ''))}」"
            if h.get("query"):
                where += f"，检索词「{h.get('query')}」"
            if extra.get("search_rank"):
                where += f"，搜索结果第 {extra.get('search_rank')} 位"
            lines.append(f"- **在哪里找到**：{where}")
            lines.append(f"- **出处 / 来源页**：{h.get('page_url') or '（无）'}")
            lines.append(f"- **作者**：{h.get('author') or '未知'}")
            if h.get("published_at"):
                lines.append(f"- **发布时间**：{h.get('published_at')}")
            lines.append(f"- **图片原始地址**：{h.get('image_url') or '（无）'}")
            if h.get("kind") == "video":
                t = h.get("timestamp_sec")
                lines.append(f"- **视频地址**：{h.get('video_url') or h.get('page_url') or '（无）'}")
                lines.append(f"- **命中时间点**：**{format_tc(t)}**（{t:.2f} 秒）")
                if extra.get("duration_text") or extra.get("duration"):
                    lines.append(f"- **视频时长**：{extra.get('duration_text') or format_tc(extra.get('duration'))}")
            if h.get("screenshot_path"):
                lines.append(f"- **命中截图**：`{h.get('screenshot_path')}`")
            if h.get("local_path") and h.get("local_path") != h.get("screenshot_path"):
                lines.append(f"- **原件缓存**：`{h.get('local_path')}`")
            if h.get("candidate_id"):
                cand = next((c for c in candidates if c.get("id") == h["candidate_id"]), None)
                if cand:
                    sub = cand.get("subscores") or {}
                    if sub:
                        lines.append(f"- **分项评分**：template={sub.get('template')} / pHash={sub.get('phash')} / hash_sim={sub.get('hash_sim')} / color={sub.get('color')} / feature={sub.get('feature')}")
            lines.append("")

    if suspects:
        lines.append("## 疑似 / 待验证（未达阈值）")
        lines.append("")
        for idx, s in enumerate(suspects[:30], 1):
            lines.append(f"- **{idx}. [{label(s.get('platform', ''))}] {s.get('title') or '无标题'}** — {float(s.get('score') or 0):.4f}　{label(s.get('platform', ''))}　{s.get('page_url') or ''}　截图 `{s.get('screenshot_path') or ''}`")
        lines.append("")

    video_items = [v for v in videos if v.get("kind") == "video"]
    if video_items:
        lines.append("## 视频扫描明细")
        lines.append("")
        lines.append("| 平台 | 标题 | 最佳分数 | 时间点 | 时长 | 状态 |")
        lines.append("| --- | --- | ---: | --- | ---: | --- |")
        for v in video_items[:30]:
            t = v.get("timestamp_sec")
            lines.append(f"| {label(v.get('platform', ''))} | {(v.get('title') or '')[:40].replace('|', '/')} | {float(v.get('score') or 0):.4f} | {format_tc(t) if t is not None else '-'} | {format_tc(v.get('duration_sec')) if v.get('duration_sec') else '-'} | {v.get('status')} |")
        lines.append("")

    lines.append("## 候选排行（Top 20）")
    lines.append("")
    lines.append("| # | 平台 | 标题 | 分数 | 页面 |")
    lines.append("| ---: | --- | --- | ---: | --- |")
    for i, c in enumerate(candidates[:20], 1):
        lines.append(f"| {i} | {label(c.get('platform', ''))} | {(c.get('title') or '无标题')[:50].replace('|', '/')} | {float(c.get('score') or 0):.4f} | {(c.get('page_url') or '')[:120]} |")
    lines.append("")

    lines.append("## 通道执行情况")
    lines.append("")
    for ch in stats.get("channels") or []:
        if isinstance(ch, dict):
            err = ch.get("error") or ""
            lines.append(f"- **{label(ch.get('id', ''))}**：候选 {ch.get('candidates', 0)}，已比对 {ch.get('checked', 0)}，最佳 {ch.get('best', 0)}，命中 {ch.get('hits', 0)}{'，错误：' + err if err else ''}")
        else:
            lines.append(f"- {label(str(ch))}")
    lines.append("")
    if stats.get("platform_errors"):
        lines.append("### 通道错误")
        for pid, err in (stats.get("platform_errors") or {}).items():
            lines.append(f"- {label(pid)}：{err}")
        lines.append("")

    if logs:
        lines.append("## 运行日志（末尾）")
        lines.append("")
        for lg in logs[-80:]:
            lines.append(f"- `{_fmt_time(lg.get('ts'))}` [{lg.get('level', 'info')}] {lg.get('message', '')}")
        lines.append("")
    lines.append("---")
    lines.append("由 PictTrace 自动生成；未达阈值的候选统一标记为“疑似/待验证”，不作为确定出处。")
    lines.append("")
    return "\n".join(lines)


def generate_reports(db: Any, task_id: str, data_dir: Path, settings: dict | None = None) -> dict:
    detail = db.get_task_detail(task_id)
    if not detail:
        return {}
    task = detail["task"]
    reports_dir = Path(data_dir) / "reports"
    reports_dir.mkdir(parents=True, exist_ok=True)
    md = build_markdown(detail, detail.get("logs"))
    md_path = reports_dir / f"{task_id}.md"
    md_path.write_text(md, encoding="utf-8")
    payload = {
        "generated_at": time.time(),
        "task": task,
        "summary": {
            "hits": len(detail.get("hits") or []),
            "suspects": len(detail.get("suspects") or []),
            "candidates": len(detail.get("candidates") or []),
            "videos": len(detail.get("videos") or []),
        },
        "hits": detail.get("hits") or [],
        "suspects": detail.get("suspects") or [],
        "videos": detail.get("videos") or [],
        "candidates": detail.get("candidates") or [],
        "logs": detail.get("logs") or [],
    }
    json_path = reports_dir / f"{task_id}.json"
    json_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")

    result = {
        "json_path": str(json_path),
        "md_path": str(md_path),
        "md_rel": f"reports/{task_id}.md",
        "json_rel": f"reports/{task_id}.json",
        "markdown": md,
        "summary": payload["summary"],
    }

    cfg = settings or db.get_settings(masked=False)
    log_appended = False
    if cfg.get("auto_append_log", True):
        try:
            log_name = sanitize_component(str(cfg.get("log_file_name") or "溯源日志.md"), "溯源日志.md", 64)
            if not log_name.lower().endswith(".md"):
                log_name += ".md"
            log_path = Path(data_dir) / log_name
            channels = task.get("stats", {}).get("channels") or []
            channel_names = [label(c if isinstance(c, str) else c.get("id", "")) for c in channels]
            lines = []
            now_str = datetime.now().strftime("%Y-%m-%d %H:%M")
            lines.append(f"\n## {now_str} 任务：{task.get('title') or '未命名'}（{task_id[:8]}）\n")
            lines.append(f"- **结论：{_summary_line(task, detail.get('hits') or [], detail.get('suspects') or [], task.get('stats') or {}, channel_names)}**\n")
            for h in (detail.get("hits") or [])[:20]:
                tpart = ""
                if h.get("kind") == "video" and h.get("timestamp_sec") is not None:
                    tpart = f"　时间点 **{format_tc(h.get('timestamp_sec'))}**"
                lines.append(
                    f"- 命中 [{label(h.get('platform', ''))}] {h.get('title') or ''} | 分数 {float(h.get('score') or 0):.4f} | "
                    f"检索词「{h.get('query') or ''}」 | 出处 {h.get('page_url') or ''} | 作者 {h.get('author') or '未知'}{tpart} | 截图 `{h.get('screenshot_path') or ''}`\n"
                )
            if not (detail.get("hits") or []):
                lines.append(f"- 阈值 {task.get('options', {}).get('threshold', 0.85)}；最高候选 {float(task.get('stats', {}).get('top_score') or 0):.4f}\n")
            with open(log_path, "a", encoding="utf-8") as fh:
                fh.write("".join(lines))
            log_appended = True
            result["log_path"] = str(log_path)
        except Exception:
            log_appended = False
    result["log_appended"] = log_appended
    return result