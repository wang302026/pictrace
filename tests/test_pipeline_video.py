"""End-to-end pipeline test with a fake video adapter + local HTTP video server."""
from __future__ import annotations

import functools
import http.server
import os
import shutil
import subprocess
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import patch

from PIL import Image, ImageDraw

from app.adapters.base import BaseAdapter, Candidate
from app.config import AppConfig
from app.db import Database
from app.keywords import normalize_options
from app.matcher import TargetImage
from app.pipeline import Pipeline


def _make_target(path: Path) -> Path:
    img = Image.new("RGB", (320, 320), (150, 168, 170))
    d = ImageDraw.Draw(img)
    d.rectangle([0, 0, 320, 120], fill=(208, 213, 208))
    d.rectangle([0, 185, 320, 320], fill=(92, 124, 120))
    for i in range(16):
        y = 200 + (i * 7) % 28
        d.line([(i * 20, y), (i * 20 + 32, y + 4)], fill=(205, 218, 214), width=2)
    d.ellipse([76, 38, 244, 237], fill=(20, 22, 28))
    d.rectangle([86, 120, 234, 250], fill=(20, 22, 28))
    d.ellipse([112, 88, 208, 196], fill=(235, 222, 208))
    d.pieslice([106, 52, 214, 150], 180, 360, fill=(20, 22, 28))
    d.rectangle([108, 108, 212, 144], fill=(20, 22, 28))
    d.ellipse([136, 146, 150, 162], fill=(8, 8, 10))
    d.ellipse([170, 146, 184, 162], fill=(8, 8, 10))
    d.polygon([(58, 250), (112, 212), (208, 212), (262, 250), (278, 320), (42, 320)], fill=(238, 238, 232))
    d.polygon([(92, 224), (160, 280), (228, 224), (244, 252), (160, 320), (76, 252)], fill=(24, 28, 36))
    d.polygon([(146, 266), (174, 266), (160, 312)], fill=(190, 50, 54))
    for i in range(3):
        d.line([(84 + i * 4, 232 + i * 18), (132 + i * 2, 272 + i * 18)], fill=(245, 245, 240), width=3)
        d.line([(236 - i * 4, 232 + i * 18), (188 + i * 2, 272 + i * 18)], fill=(245, 245, 240), width=3)
    d.ellipse([154, 256, 168, 270], fill=(250, 228, 180))
    path.parent.mkdir(parents=True, exist_ok=True)
    img.save(path)
    return path


def _make_video(target: Path, out: Path) -> Path:
    if not shutil.which("ffmpeg"):
        raise unittest.SkipTest("ffmpeg not available")
    cmd = [
        "ffmpeg", "-hide_banner", "-loglevel", "error", "-y",
        "-f", "lavfi", "-i", "color=c=0x202030:s=320x320:r=10:d=4",
        "-loop", "1", "-i", str(target),
        "-filter_complex",
        "[1:v]scale=320:320,trim=duration=4,setpts=PTS-STARTPTS[t];"
        "[0:v][t]concat=n=2:v=1:a=0,fps=10,format=yuv420p[v]",
        "-map", "[v]", "-c:v", "libx264", "-preset", "ultrafast", "-crf", "23", "-t", "8", str(out),
    ]
    proc = subprocess.run(cmd, capture_output=True, text=True)
    if proc.returncode != 0:
        raise unittest.SkipTest(f"ffmpeg libx264 unavailable: {proc.stderr[:200]}")
    return out


class _QuietHandler(http.server.SimpleHTTPRequestHandler):
    def log_message(self, fmt, *args):  # noqa: A003
        pass


class FakeVideoAdapter(BaseAdapter):
    id = "fakevideo"
    name = "FakeVideo"
    category = "video"
    kinds = ("image", "video")
    default_enabled = True
    cookie_setting = ""
    description = "test adapter"

    def __init__(self, video_url: str):
        self.video_url = video_url
        self.calls = 0

    def availability(self, settings):
        return True, ""

    def search(self, ctx):
        self.calls += 1
        ctx.info("FakeVideo search invoked")
        return [Candidate(
            platform=self.id, kind="video", title="测试视频·水手服少女",
            page_url="https://example.com/videos/1", image_url="", video_url="",
            author="测试作者", published_at="2026-12-24", query="水手服 测试",
            source="fake", external_id="vid123",
        )]

    def prepare_video(self, cand, ctx):
        return self.video_url, {}


class PipelineVideoTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = Path(tempfile.mkdtemp(prefix="pictrace-test-pipeline-"))
        cls.target_path = _make_target(cls.tmp / "target.png")
        cls.video_path = _make_video(cls.target_path, cls.tmp / "clip.mp4")
        cls.server = http.server.ThreadingHTTPServer(
            ("127.0.0.1", 0), functools.partial(_QuietHandler, directory=str(cls.tmp))
        )
        cls.port = cls.server.server_address[1]
        cls.thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.thread.start()
        cls.video_url = f"http://127.0.0.1:{cls.port}/clip.mp4"

    @classmethod
    def tearDownClass(cls):
        try:
            cls.server.shutdown()
            cls.server.server_close()
        finally:
            shutil.rmtree(cls.tmp, ignore_errors=True)

    def test_pipeline_video_hit_screenshot_and_report(self):
        data_dir = self.tmp / "data"
        with patch.dict(os.environ, {"PICTRACE_DATA_DIR": str(data_dir), "PICTRACE_ALLOW_PRIVATE_URLS": "1"}):
            cfg = AppConfig.from_env()
        cfg.allow_private_urls = True
        db = Database(cfg.db_path)
        target = TargetImage(str(self.target_path))
        raw_options = {
            "enabled_platforms": ["fakevideo"],
            "video_enabled": True,
            "video_fps": 5.0,
            "video_max_seconds": 30,
            "video_max_candidates_per_platform": 5,
            "video_max_total": 5,
            "video_max_frames": 2000,
            "threshold": 0.85,
            "suspect_margin": 0.10,
            "max_pages": 1,
            "max_results_per_platform": 5,
            "max_queries_per_platform": 1,
            "request_delay": 0.0,
            "request_timeout": 8,
            "download_timeout": 8,
            "keywords": ["测试"],
            "use_default_keywords": False,
            "auto_append_log": True,
        }
        opts = normalize_options(raw_options, db.get_settings(masked=False))
        task = db.create_task(
            title="视频帧集成测试", image_path=str(self.target_path), asset_id="",
            image_meta=target.info(), options=opts, status="queued",
        )
        tid = task["id"]
        adapter = FakeVideoAdapter(self.video_url)
        with patch("app.pipeline.get_adapters", return_value=([adapter], [])):
            status = Pipeline(db, cfg).run(tid, threading.Event())
        self.assertEqual(status, "completed")
        detail = db.get_task_detail(tid)
        t = detail["task"]
        self.assertEqual(t["status"], "completed")
        self.assertEqual(t["progress"], 100.0)
        stats = t["stats"]
        self.assertEqual(stats["verified_hits"], 1, msg=str(stats))
        self.assertEqual(stats["video_hits"], 1)
        self.assertEqual(stats["videos_scanned"], 1)
        self.assertGreater(stats["video_frames"], 20)
        self.assertGreaterEqual(stats["top_score"], 0.85)
        self.assertEqual(len(detail["hits"]), 1)
        hit = detail["hits"][0]
        self.assertEqual(hit["kind"], "video")
        self.assertEqual(hit["platform"], "fakevideo")
        self.assertEqual(hit["author"], "测试作者")
        self.assertAlmostEqual(hit["timestamp_sec"], 4.0, delta=0.5)
        self.assertTrue(hit["screenshot_path"].startswith("hits/命中_fakevideo_vid123_"), hit["screenshot_path"])
        self.assertTrue(hit["screenshot_path"].endswith(".png"))
        shot = cfg.data_dir / hit["screenshot_path"]
        self.assertTrue(shot.exists() and shot.stat().st_size > 1000)
        self.assertTrue(any("00-04" in hit["screenshot_path"] for _ in [0]), hit["screenshot_path"])
        # candidate record for video
        vids = detail["videos"]
        self.assertEqual(len(vids), 1)
        self.assertEqual(vids[0]["status"], "verified")
        self.assertIsInstance(vids[0]["subscores"], dict)
        self.assertIn("template", vids[0]["subscores"])
        # markdown report includes exact timestamp and screenshot path
        md = (cfg.data_dir / "reports" / f"{tid}.md").read_text(encoding="utf-8")
        self.assertIn("视频帧", md)
        self.assertIn("00:04", md)
        self.assertIn("测试视频·水手服少女", md)
        self.assertIn("fakevideo", md)
        self.assertIn("**状态**：completed", md)
        self.assertIn("100.0%", md)
        # JSON report
        js = (cfg.data_dir / "reports" / f"{tid}.json").read_text(encoding="utf-8")
        self.assertIn('"kind": "video"', js)
        # append-only log was created
        log_path = cfg.data_dir / "溯源日志.md"
        self.assertTrue(log_path.exists())
        self.assertIn("视频帧集成测试", log_path.read_text(encoding="utf-8"))
        self.assertTrue(stats.get("log_appended"))
        # cleanup copied video cache are removed (tmp dirs cleaned)
        self.assertFalse((cfg.videos_dir / tid).exists() and any((cfg.videos_dir / tid).iterdir()))


if __name__ == "__main__":
    unittest.main()