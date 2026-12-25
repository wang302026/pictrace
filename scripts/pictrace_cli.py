#!/usr/bin/env python3
"""PictTrace 命令行客户端（仅依赖 Python 标准库）。

用于无浏览器环境、CI 或定时任务中调用 PictTrace HTTP API：
  1. 上传本地图片或提交图片 URL 创建溯源任务；
  2. 轮询任务状态并打印进度；
  3. 下载 Markdown 报告和 ZIP 证据包。

示例：
  python scripts/pictrace_cli.py --base-url http://127.0.0.1:8000 health
  python scripts/pictrace_cli.py platforms
  python scripts/pictrace_cli.py run --image ./avatar.png --title "头像溯源" \
      --platforms duitang,sogou_images,bilibili --no-video \
      --report-out report.md --zip-out evidence.zip
  python scripts/pictrace_cli.py status <task_id> --wait
"""
from __future__ import annotations

import argparse
import base64
import json
import mimetypes
import os
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from pathlib import Path

DEFAULT_BASE = os.environ.get("PICTRACE_BASE_URL", "http://127.0.0.1:8000")


def _auth_header(auth: str | None) -> dict:
    if not auth:
        user = os.environ.get("PICTRACE_AUTH_USER", "")
        password = os.environ.get("PICTRACE_AUTH_PASSWORD", "")
        if user and password:
            auth = f"{user}:{password}"
    if not auth:
        return {}
    token = base64.b64encode(auth.encode("utf-8")).decode("ascii")
    return {"Authorization": f"Basic {token}"}


def request(base: str, method: str, path: str, *, data: bytes | None = None,
            headers: dict | None = None, auth: str | None = None, timeout: float = 120.0):
    url = base.rstrip("/") + path
    req = urllib.request.Request(url, data=data, method=method)
    for k, v in (headers or {}).items():
        req.add_header(k, v)
    for k, v in _auth_header(auth).items():
        req.add_header(k, v)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            body = resp.read()
            ctype = resp.headers.get("Content-Type", "")
            return resp.status, body, ctype
    except urllib.error.HTTPError as exc:
        body = exc.read()
        detail = body.decode("utf-8", "replace")[:1000]
        raise SystemExit(f"[HTTP {exc.code}] {method} {url}\n{detail}") from exc
    except urllib.error.URLError as exc:
        raise SystemExit(f"[连接失败] {url}: {exc.reason}") from exc


def json_request(base: str, method: str, path: str, payload: dict | None = None,
                 auth: str | None = None, timeout: float = 120.0) -> dict:
    data = json.dumps(payload or {}, ensure_ascii=False).encode("utf-8") if payload is not None else None
    headers = {"Accept": "application/json"}
    if data is not None:
        headers["Content-Type"] = "application/json"
    _, body, _ = request(base, method, path, data=data, headers=headers, auth=auth, timeout=timeout)
    return json.loads(body.decode("utf-8"))


def multipart(fields: dict[str, str], file_field: str, file_path: Path) -> tuple[bytes, str]:
    boundary = "----pictrace" + uuid.uuid4().hex
    lines: list[bytes] = []
    for key, value in fields.items():
        lines.append(f"--{boundary}\r\n".encode())
        lines.append(f'Content-Disposition: form-data; name="{key}"\r\n\r\n'.encode("utf-8"))
        lines.append(str(value).encode("utf-8") + b"\r\n")
    filename = file_path.name
    ctype = mimetypes.guess_type(filename)[0] or "application/octet-stream"
    lines.append(f"--{boundary}\r\n".encode())
    lines.append(
        f'Content-Disposition: form-data; name="{file_field}"; filename="{filename}"\r\n'.encode("utf-8")
    )
    lines.append(f"Content-Type: {ctype}\r\n\r\n".encode())
    lines.append(file_path.read_bytes() + b"\r\n")
    lines.append(f"--{boundary}--\r\n".encode())
    return b"".join(lines), f"multipart/form-data; boundary={boundary}"


def cmd_health(args) -> int:
    data = json_request(args.base_url, "GET", "/api/health", auth=args.auth)
    print(json.dumps(data, ensure_ascii=False, indent=2))
    return 0


def cmd_platforms(args) -> int:
    data = json_request(args.base_url, "GET", "/api/platforms", auth=args.auth)
    rows = data.get("platforms") or data.get("items") or data
    if not isinstance(rows, list):
        print(json.dumps(data, ensure_ascii=False, indent=2))
        return 0
    print(f"{'ID':<18} {'名称':<30} {'类别':<9} {'类型':<12} {'默认':<5} 可用 / 说明")
    for p in rows:
        avail = "可用" if p.get("available") else "不可用"
        reason = p.get("availability_reason") or ""
        print(
            f"{p.get('id', ''):<18} {str(p.get('name', ''))[:28]:<30} {p.get('category', ''):<9} "
            f"{','.join(p.get('kinds') or []):<12} {str(p.get('default_enabled')):<5} {avail} {reason}"
        )
    print(f"\n共 {len(rows)} 个平台")
    return 0


def _build_options(args) -> dict:
    opts: dict = {
        "threshold": args.threshold,
        "video_enabled": not args.no_video,
        "video_fps": args.fps,
        "max_results_per_platform": args.max_results,
        "max_queries_per_platform": args.max_queries,
        "max_pages": args.max_pages,
        "expand_notes": not args.no_expand_notes,
    }
    if args.video_max_seconds:
        opts["video_max_seconds"] = args.video_max_seconds
    if args.video_max_candidates is not None:
        opts["video_max_candidates_per_platform"] = args.video_max_candidates
    if args.use_default_keywords is not None:
        opts["use_default_keywords"] = args.use_default_keywords
    if args.platforms:
        opts["enabled_platforms"] = [x.strip() for x in args.platforms.split(",") if x.strip()]
    return opts


def cmd_run(args) -> int:
    options = _build_options(args)
    keywords = [x.strip() for x in (args.keywords or "").splitlines() if x.strip()]
    if args.image:
        image = Path(args.image).expanduser().resolve()
        if not image.is_file():
            raise SystemExit(f"图片不存在: {image}")
        fields = {
            "title": args.title or f"溯源 · {image.name[:40]}",
            "options": json.dumps(options, ensure_ascii=False),
            "keywords": "\n".join(keywords),
        }
        body, ctype = multipart(fields, "file", image)
        _, resp_body, _ = request(args.base_url, "POST", "/api/tasks/upload", data=body,
                                  headers={"Content-Type": ctype, "Accept": "application/json"},
                                  auth=args.auth, timeout=180)
    elif args.url:
        payload = {"title": args.title or "图片 URL 溯源", "image_url": args.url,
                   "options": options, "keywords": keywords}
        _, resp_body, _ = request(args.base_url, "POST", "/api/tasks", data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
                                  headers={"Content-Type": "application/json", "Accept": "application/json"},
                                  auth=args.auth, timeout=180)
    else:
        raise SystemExit("run 需要 --image 或 --url")
    data = json.loads(resp_body.decode("utf-8"))
    task_id = data["task_id"]
    print(f"任务已创建: {task_id}\n详情: {args.base_url.rstrip('/')}/#task/{task_id}")
    if args.no_wait:
        return 0
    return _wait_task(args, task_id)


def cmd_status(args) -> int:
    data = json_request(args.base_url, "GET", f"/api/tasks/{args.task_id}", auth=args.auth)
    task = data.get("task") or data
    _print_task(task)
    if args.wait and task.get("status") not in ("completed", "failed", "cancelled"):
        return _wait_task(args, args.task_id)
    if args.report_out:
        _download(args, args.task_id, "md", Path(args.report_out))
    if args.zip_out:
        _download(args, args.task_id, "zip", Path(args.zip_out))
    return 0


def cmd_export(args) -> int:
    _download(args, args.task_id, args.format, Path(args.out))
    return 0


def _download(args, task_id: str, fmt: str, out: Path) -> None:
    path = f"/api/tasks/{task_id}/export" if fmt == "zip" else f"/api/tasks/{task_id}/report?format={fmt}"
    _, body, _ = request(args.base_url, "GET", path, auth=args.auth, timeout=180)
    out = out.expanduser().resolve()
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_bytes(body)
    print(f"已保存 {fmt}: {out} ({len(body)} bytes)")


def _print_task(task: dict) -> None:
    stats = task.get("stats") or {}
    print(f"[{task.get('status')}] {task.get('title')}  进度 {task.get('progress', 0)}%  {task.get('stage', '')}")
    print(f"  统计: 图片比对 {stats.get('images_checked', 0)} | 命中 {stats.get('hits', 0)} | "
          f"疑似 {stats.get('suspects', 0)} | 视频扫描 {stats.get('videos_checked', 0)} | "
          f"最高分 {stats.get('top_score', 0)}")
    hit_list = task.get("hits") or []
    for h in hit_list[:10]:
        ts = h.get("timestamp_sec")
        where = f" @ {int(ts // 60):02d}:{int(ts % 60):02d}" if ts is not None else ""
        print(f"  命中 {h.get('platform')} {h.get('kind')} {h.get('score')}{where}  {h.get('title') or ''}  {h.get('page_url') or ''}")
        if h.get("screenshot_url"):
            print(f"    截图: {h.get('screenshot_url')}")


def _wait_task(args, task_id: str) -> int:
    started = time.time()
    last_line = ""
    last_fetch = 0.0
    while True:
        data = json_request(args.base_url, "GET", f"/api/tasks/{task_id}", auth=args.auth)
        task = data.get("task") or data
        line = f"[{task.get('status')}] {task.get('progress', 0)}% {task.get('stage', '')}"
        now = time.time()
        if line != last_line or now - last_fetch >= 15:
            print(time.strftime("%H:%M:%S"), line.replace("\n", " | "), flush=True)
            last_line = line
            last_fetch = now
        if task.get("status") in ("completed", "failed", "cancelled"):
            _print_task(task)
            if task.get("status") == "failed":
                print("任务失败，请查看运行日志或调高平台超时/检查网络与 Cookie。", file=sys.stderr)
            if args.report_out:
                _download(args, task_id, "md", Path(args.report_out))
            if args.zip_out:
                _download(args, task_id, "zip", Path(args.zip_out))
            return 0 if task.get("status") == "completed" else 2
        time.sleep(args.poll_interval)


def main() -> int:
    parser = argparse.ArgumentParser(description="PictTrace 图片溯源命令行客户端")
    parser.add_argument("--base-url", default=DEFAULT_BASE, help="服务地址，默认 %(default)s")
    parser.add_argument("--auth", default=None, help="Basic Auth 凭据 user:password（默认读环境变量）")
    sub = parser.add_subparsers(dest="command", required=True)

    sub.add_parser("health", help="检查服务健康状态").set_defaults(func=cmd_health)
    sub.add_parser("platforms", help="列出平台与可用性").set_defaults(func=cmd_platforms)

    p_run = sub.add_parser("run", help="创建溯源任务并等待结果")
    p_run.add_argument("--image", help="本地图片路径")
    p_run.add_argument("--url", help="公网图片 URL")
    p_run.add_argument("--title", default="")
    p_run.add_argument("--platforms", default="", help="逗号分隔的平台 id，留空=使用设置中的默认启用平台")
    p_run.add_argument("--keywords", default="", help="自定义关键词，每行一条")
    p_run.add_argument("--threshold", type=float, default=0.85)
    p_run.add_argument("--max-results", type=int, default=80)
    p_run.add_argument("--max-queries", type=int, default=6)
    p_run.add_argument("--max-pages", type=int, default=2)
    p_run.add_argument("--fps", type=float, default=5.0, help="视频抽帧率，最低 5")
    p_run.add_argument("--no-video", action="store_true", help="仅图片扫描，不下载/比对视频")
    p_run.add_argument("--video-max-seconds", type=int, default=0, help="单视频最长扫描秒数（默认继承服务设置）")
    p_run.add_argument("--video-max-candidates", type=int, default=None, help="每平台最多视频候选数")
    p_run.add_argument("--no-expand-notes", action="store_true", help="不展开图集/笔记全部配图")
    p_run.add_argument("--use-default-keywords", type=bool, default=None, help="是否同时使用设置中的默认关键词")
    p_run.add_argument("--no-wait", action="store_true", help="提交后立即返回，不等待完成")
    p_run.add_argument("--poll-interval", type=float, default=2.0)
    p_run.add_argument("--report-out", default="", help="完成后保存 Markdown 报告的路径")
    p_run.add_argument("--zip-out", default="", help="完成后保存 ZIP 证据包的路径")
    p_run.set_defaults(func=cmd_run)

    p_st = sub.add_parser("status", help="查看任务状态，可等待完成并导出")
    p_st.add_argument("task_id")
    p_st.add_argument("--wait", action="store_true")
    p_st.add_argument("--poll-interval", type=float, default=2.0)
    p_st.add_argument("--report-out", default="")
    p_st.add_argument("--zip-out", default="")
    p_st.set_defaults(func=cmd_status)

    p_ex = sub.add_parser("export", help="导出报告或证据包")
    p_ex.add_argument("task_id")
    p_ex.add_argument("--format", choices=["md", "json", "zip"], default="md")
    p_ex.add_argument("--out", required=True)
    p_ex.set_defaults(func=cmd_export)

    args = parser.parse_args()
    return args.func(args)


if __name__ == "__main__":
    raise SystemExit(main())