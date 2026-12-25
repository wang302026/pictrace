"""Tests for automatic OCR clue extraction, border cropping, frame matching and ranking metadata."""
from __future__ import annotations

import io
import unittest

import cv2
import numpy as np
from PIL import Image, ImageDraw

from app.adapters.search_engines import BilibiliAdapter
from app.config import DEFAULT_KEYWORDS
from app.matcher import TargetImage, find_content_box
from app.ocr import extract_clues, _split_latin_token
from app.reporting import build_markdown


class OcrClueTests(unittest.TestCase):
    def test_split_watermark_glued_with_platform(self):
        self.assertIn("AuGoldMC", _split_latin_token("AuGoldMCbilibili"))
        self.assertEqual(_split_latin_token("bilibili"), [])

    def test_extract_clues_from_screenshot_lines(self):
        lines = [
            {"text": "候爆了一次，不行了下划线亲自挑选并带出来的领导啊·真不让人省心", "confidence": 0.98},
            {"text": "uGoldMcbilibili", "confidence": 0.82},
            {"text": "Q334人正在看", "confidence": 0.93},
        ]
        info = extract_clues(lines)
        self.assertIn("uGoldMc", info["latin_tokens"])
        self.assertNotIn("uGoldMcbilibili", info["latin_tokens"])
        self.assertNotIn("Q334人正在看", info["text"])
        self.assertIn("bilibili", info["platform_hints"])
        self.assertIn("下划线", info["cn_keywords"])
        self.assertIn("uGoldMc", info["queries"])
        self.assertTrue(info["has_clues"])

    def test_mixed_case_watermark_token_is_first_query(self):
        info = extract_clues([
            {"text": "short 貌似为防卡所有 tnt", "confidence": 0.9},
            {"text": "AuGoldMC bilibili", "confidence": 0.95},
            {"text": "DizoBuildblew up", "confidence": 0.9},
        ])
        self.assertEqual(info["queries"][0], "AuGoldMC")
        self.assertGreaterEqual(info["latin_tokens"].index("AuGoldMC"), 0)
        self.assertLess(info["latin_tokens"].index("AuGoldMC"), info["latin_tokens"].index("tnt"))

    def test_duration_parser(self):
        self.assertEqual(BilibiliAdapter._parse_duration("28:50"), 1730)
        self.assertEqual(BilibiliAdapter._parse_duration("03:59:59"), 14399)
        self.assertEqual(BilibiliAdapter._parse_duration(767), 767)


class ContentCropAndFrameMatchTests(unittest.TestCase):
    def _make_screenshot(self) -> Image.Image:
        # 800x450 canvas with 100px black side bars and 25px top/bottom bars; content 600x400
        canvas = Image.new("RGB", (800, 450), (8, 8, 8))
        content = Image.new("RGB", (600, 400), (150, 30, 34))
        d = ImageDraw.Draw(content)
        for i in range(0, 600, 24):
            for j in range(0, 400, 24):
                if (i * 7 + j * 13) % 5 == 0:
                    d.rectangle([i, j, i + 15, j + 15], fill=(240, 235, 228))
                elif (i + j) % 7 == 0:
                    d.rectangle([i, j, i + 20, j + 10], fill=(200, 190, 190))
        d.rectangle([0, 0, 600, 36], fill=(20, 20, 20))
        d.text((12, 8), "subtitle line that should not kill matching", fill=(255, 255, 255))
        canvas.paste(content, (100, 25))
        return canvas

    def test_find_content_box_trims_bars(self):
        img = self._make_screenshot()
        box = find_content_box(img)
        self.assertIsNotNone(box)
        x0, y0, x1, y1 = box
        self.assertLessEqual(x0, 115)
        self.assertGreaterEqual(x1, 685)
        self.assertLessEqual(y0, 70)
        self.assertGreaterEqual(y1, 380)

    def test_pasted_frame_is_verified_and_unrelated_is_not(self):
        buf = io.BytesIO()
        self._make_screenshot().save(buf, format="PNG")
        target = TargetImage(buf.getvalue())
        bgr = cv2.cvtColor(np.asarray(target.image), cv2.COLOR_RGB2BGR)
        frame = np.full((450, 800, 3), 20, np.uint8)
        frame[25:425, 100:700] = cv2.resize(bgr[25:425, 100:700], (600, 400))
        self.assertGreater(target.coarse_frame_score(frame), 0.38)
        res = target.compare_frame_bgr(frame, fast=False)
        self.assertGreaterEqual(res.score, 0.85, msg=str(res.to_dict()))
        self.assertTrue(res.gate_ok, msg=str(res.to_dict()))

        other = np.zeros((450, 800, 3), np.uint8)
        other[:, :] = (30, 120, 40)
        cv2.circle(other, (400, 220), 120, (250, 240, 30), -1)
        self.assertLess(target.coarse_frame_score(other), 0.38)
        res2 = target.compare_frame_bgr(other, fast=False)
        self.assertLess(res2.score, 0.85)
        self.assertFalse(res2.gate_ok)


class RankingReportTests(unittest.TestCase):
    def test_default_auto_keyword_starts_with_proven_query(self):
        self.assertTrue(DEFAULT_KEYWORDS[0].startswith("水手服 黑短发 动漫女头 海边"))

    def test_report_shows_query_rank_author_and_publish_time(self):
        detail = {
            "task": {"title": "t", "status": "completed", "progress": 100.0,
                     "options": {"threshold": 0.85}, "stats": {}},
            "hits": [{"candidate_id": "c1", "platform": "sogou_images", "title": "x",
                      "score": 1.0, "page_url": "https://example.com/p", "kind": "image"}],
            "candidates": [{"id": "c1", "query": "水手服 黑短发 动漫女头 海边",
                            "author": "tester", "published_at": "2024年4月3日 8:39",
                            "raw": {"extra": {"search_rank": 17}}}],
            "suspects": [], "videos": [], "logs": [],
        }
        md = build_markdown(detail)
        self.assertIn("检索词「水手服 黑短发 动漫女头 海边」", md)
        self.assertIn("搜索结果第 17 位", md)
        self.assertIn("**作者**：tester", md)
        self.assertIn("2024年4月3日 8:39", md)


if __name__ == "__main__":
    unittest.main()
