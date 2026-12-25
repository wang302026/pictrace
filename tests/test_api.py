"""API + persistence smoke tests using FastAPI TestClient with isolated data dir."""
from __future__ import annotations

import io
import os
import shutil
import tempfile
import time
import unittest
import zipfile

# Must be set BEFORE importing app.main (config is resolved at import time)
_TEST_DATA_DIR = tempfile.mkdtemp(prefix="pictrace-test-api-")
os.environ["PICTRACE_DATA_DIR"] = _TEST_DATA_DIR
os.environ["PICTRACE_ALLOW_PRIVATE_URLS"] = "0"

from fastapi.testclient import TestClient  # noqa: E402
from PIL import Image, ImageDraw  # noqa: E402

import app.main as main_module  # noqa: E402


def _png_bytes() -> bytes:
    img = Image.new("RGB", (128, 128), (150, 168, 170))
    d = ImageDraw.Draw(img)
    d.rectangle([0, 80, 128, 128], fill=(92, 120, 118))
    d.ellipse([30, 20, 98, 90], fill=(22, 24, 30))
    d.rectangle([40, 40, 88, 76], fill=(235, 222, 208))
    d.ellipse([48, 52, 56, 60], fill=(8, 8, 10))
    d.ellipse([72, 52, 80, 60], fill=(8, 8, 10))
    buf = io.BytesIO()
    img.save(buf, "PNG")
    return buf.getvalue()


class ApiSmokeTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.client = TestClient(main_module.app)
        cls.client.__enter__()

    @classmethod
    def tearDownClass(cls):
        try:
            cls.client.__exit__(None, None, None)
        finally:
            shutil.rmtree(_TEST_DATA_DIR, ignore_errors=True)

    def _wait_task(self, task_id: str, timeout: float = 20.0) -> dict:
        t0 = time.time()
        last = None
        while time.time() - t0 < timeout:
            last = self.client.get(f"/api/tasks/{task_id}").json()
            if last["task"]["status"] in ("completed", "failed", "cancelled"):
                return last
            time.sleep(0.25)
        self.fail(f"task {task_id} did not finish in {timeout}s: {last and last['task']}")

    def test_01_health_index_and_static(self):
        r = self.client.get("/api/health")
        self.assertEqual(r.status_code, 200)
        h = r.json()
        self.assertTrue(h["ok"])
        self.assertEqual(h["arch"], os.uname().machine)
        self.assertIn("ffmpeg", h["capabilities"])
        self.assertIn("counts", h)
        r = self.client.get("/")
        self.assertEqual(r.status_code, 200)
        self.assertIn("PictTrace", r.text)
        self.assertIn("/static/app.js", r.text)
        self.assertEqual(self.client.get("/static/app.js").status_code, 200)
        self.assertEqual(self.client.get("/static/style.css").status_code, 200)
        self.assertEqual(self.client.get("/api/health").json()["name"], "PictTrace")

    def test_02_platforms_metadata(self):
        data = self.client.get("/api/platforms").json()
        self.assertEqual(data["total"], 28)
        by_id = {p["id"]: p for p in data["items"]}
        expected = {"bilibili", "douyin", "xiaohongshu", "weibo", "duitang", "huaban", "yandex_reverse",
                    "saucenao", "iqdb", "trace_moe", "baidu_reverse", "yandex_images", "sogou_images",
                    "yande_re", "danbooru", "zerochan", "web_dork", "pixiv", "youtube"}
        self.assertTrue(expected.issubset(by_id.keys()))
        for p in data["items"]:
            for key in ("id", "name", "category", "kinds", "available", "configured", "needs_auth",
                        "default_enabled", "description"):
                self.assertIn(key, p)
        self.assertTrue(by_id["google_lens_api"]["needs_auth"])
        self.assertFalse(by_id["google_lens_api"]["available"])
        self.assertIn("video", by_id["bilibili"]["kinds"])
        self.assertEqual(by_id["bilibili"]["category"], "video")

    def test_03_settings_secret_masking_and_clear(self):
        r = self.client.get("/api/settings")
        self.assertEqual(r.status_code, 200)
        s = r.json()
        self.assertIn("threshold", s["values"])
        self.assertIn("secrets_set", s)
        self.assertIn("max_note_expansions", s["values"])
        self.assertTrue(s["values"]["expand_notes"])
        # save a secret and a normal value
        r = self.client.put("/api/settings", json={"values": {"serpapi_key": "sk-test-secret", "threshold": 0.86}})
        self.assertEqual(r.status_code, 200)
        body = r.json()
        self.assertTrue(body["secrets_set"]["serpapi_key"])
        self.assertEqual(body["values"]["serpapi_key"], "********")
        self.assertAlmostEqual(body["values"]["threshold"], 0.86, places=3)
        # masked GET never returns the raw secret
        s2 = self.client.get("/api/settings").json()
        self.assertEqual(s2["values"]["serpapi_key"], "********")
        self.assertNotIn("sk-test-secret", str(s2))
        # empty secret value keeps existing secret
        self.client.put("/api/settings", json={"values": {"serpapi_key": ""}})
        self.assertTrue(self.client.get("/api/settings").json()["secrets_set"]["serpapi_key"])
        # explicit clear removes it
        r = self.client.put("/api/settings", json={"values": {}, "clear_secrets": ["serpapi_key"]})
        self.assertFalse(r.json()["secrets_set"]["serpapi_key"])
        # restore threshold for later tests
        self.client.put("/api/settings", json={"values": {"threshold": 0.85}})

    def test_04_upload_asset_and_preview(self):
        r = self.client.post("/api/assets", files={"file": ("target.png", _png_bytes(), "image/png")})
        self.assertEqual(r.status_code, 200)
        rec = r.json()
        self.assertEqual(rec["width"], 128)
        self.assertTrue(rec["asset_id"])
        self.assertTrue(rec["preview_url"].startswith("/media/uploads/"))
        r = self.client.get(rec["preview_url"])
        self.assertEqual(r.status_code, 200)
        self.assertGreater(len(r.content), 100)

    def test_05_empty_platform_task_end_to_end(self):
        asset = self.client.post("/api/assets", files={"file": ("target.png", _png_bytes(), "image/png")}).json()
        payload = {
            "title": "API 冒烟 · 空通道",
            "asset_id": asset["asset_id"],
            "options": {"enabled_platforms": [], "video_enabled": False, "threshold": 0.85, "keywords": ["测试"]},
        }
        r = self.client.post("/api/tasks", json=payload)
        self.assertEqual(r.status_code, 200)
        data = r.json()
        tid = data["task_id"]
        self.assertTrue(data["task"]["target_preview_url"].startswith("/media/uploads/"))
        detail = self._wait_task(tid)
        task = detail["task"]
        self.assertEqual(task["status"], "completed")
        self.assertEqual(task["progress"], 100.0)
        self.assertEqual(task["stats"]["verified_hits"], 0)
        self.assertEqual(detail["hits"], [])
        self.assertTrue(detail["task"]["report_urls"]["md"].endswith("format=md"))
        # detail task should expose its preview URL
        self.assertTrue(task["target_preview_url"].startswith("/media/uploads/"))
        # reports
        md = self.client.get(f"/api/tasks/{tid}/report?format=md")
        self.assertEqual(md.status_code, 200)
        self.assertIn("API 冒烟 · 空通道", md.text)
        self.assertIn("**状态**：completed", md.text)
        self.assertIn("100.0%", md.text)
        js = self.client.get(f"/api/tasks/{tid}/report?format=json").json()
        self.assertEqual(js["task"]["id"], tid)
        self.assertIn("hits", js)
        # zip export
        z = self.client.get(f"/api/tasks/{tid}/export")
        self.assertEqual(z.status_code, 200)
        self.assertEqual(z.headers["content-type"], "application/zip")
        zf = zipfile.ZipFile(io.BytesIO(z.content))
        names = zf.namelist()
        self.assertTrue(any(n.endswith(".md") for n in names))
        self.assertTrue(any(n.endswith(".json") for n in names))
        # task list has preview + counts
        lst = self.client.get("/api/tasks?limit=20").json()
        self.assertGreaterEqual(lst["total"], 1)
        match = [t for t in lst["items"] if t["id"] == tid][0]
        self.assertTrue(match["target_preview_url"].startswith("/media/uploads/"))
        self.assertEqual(match["hits_count"], 0)

    def test_06_upload_multipart_endpoint(self):
        opts = {"enabled_platforms": [], "video_enabled": False, "threshold": 0.85, "keywords": ["关键词A"]}
        r = self.client.post(
            "/api/tasks/upload",
            files={"file": ("upload.png", _png_bytes(), "image/png")},
            data={"title": "上传表单任务", "options": __import__("json").dumps(opts), "keywords": ""},
        )
        self.assertEqual(r.status_code, 200, r.text)
        tid = r.json()["task_id"]
        detail = self._wait_task(tid)
        self.assertEqual(detail["task"]["title"], "上传表单任务")
        self.assertEqual(detail["task"]["status"], "completed")

    def test_07_invalid_requests(self):
        self.assertEqual(self.client.get("/api/tasks/does-not-exist").status_code, 404)
        self.assertEqual(self.client.post("/api/tasks/does-not-exist/cancel").status_code, 400)
        self.assertEqual(self.client.post("/api/tasks/does-not-exist/retry").status_code, 404)
        r = self.client.post("/api/tasks", json={"title": "bad", "image_url": "http://127.0.0.1:9/a.png"})
        self.assertEqual(r.status_code, 400)  # SSRF / download rejection
        r = self.client.post("/api/tasks", json={"title": "missing"})
        self.assertEqual(r.status_code, 422)
        r = self.client.post("/api/assets", files={"file": ("bad.png", b"not an image", "image/png")})
        self.assertEqual(r.status_code, 400)
        r = self.client.post("/api/tasks/upload", files={"file": ("a.png", _png_bytes(), "image/png")},
                             data={"options": "not-json"})
        self.assertEqual(r.status_code, 400)

    def test_08_search_log_endpoint(self):
        r = self.client.get("/api/search-log")
        self.assertEqual(r.status_code, 200)
        data = r.json()
        self.assertIn("exists", data)
        self.assertIn("content", data)

    def test_09_retry_completed_task(self):
        asset = self.client.post("/api/assets", files={"file": ("target.png", _png_bytes(), "image/png")}).json()
        tid = self.client.post("/api/tasks", json={
            "title": "重试源任务", "asset_id": asset["asset_id"],
            "options": {"enabled_platforms": [], "video_enabled": False},
        }).json()["task_id"]
        self._wait_task(tid)
        r = self.client.post(f"/api/tasks/{tid}/retry")
        self.assertEqual(r.status_code, 200)
        new_id = r.json()["task_id"]
        self.assertNotEqual(new_id, tid)
        d = self._wait_task(new_id)
        self.assertEqual(d["task"]["status"], "completed")
        self.assertEqual(d["task"]["title"], "重试源任务")


if __name__ == "__main__":
    unittest.main()