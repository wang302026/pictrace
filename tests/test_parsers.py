"""Parser / helper unit tests (no network)."""
from __future__ import annotations

import unittest

from app.adapters.bing_util import parse_bing_rss
from app.adapters.douyin import extract_aweme_ids, parse_douyin_item, parse_douyin_share_html
from app.adapters.util import clean_text, extract_balanced_json, walk_dicts
from app.adapters.web_dork import _platform_for_url, extract_og_images, parse_fxtwitter


class UtilTests(unittest.TestCase):
    def test_extract_balanced_json_handles_braces_in_strings(self):
        text = 'prefix window._ROUTER_DATA = {"a": {"s": "x } { y"}, "arr": [1, undefined, {"k": "v"}]}; suffix'
        data = extract_balanced_json(text, "window._ROUTER_DATA = ", replace_undefined=True)
        self.assertEqual(data["a"]["s"], "x } { y")
        self.assertEqual(data["arr"][1], None)
        self.assertIsNone(extract_balanced_json("no marker here", "window._ROUTER_DATA = "))

    def test_clean_text_and_walk_dicts(self):
        self.assertEqual(clean_text("<b>Hello</b>   world  ", 20), "Hello world")
        nodes = list(walk_dicts({"a": {"b": [{"c": 1}]}}))
        self.assertGreaterEqual(len(nodes), 3)

    def test_parse_bing_rss(self):
        xml = """<?xml version="1.0" encoding="utf-8"?>
        <rss version="2.0"><channel>
          <item><title>头像合集</title><link>https://example.com/p/1</link>
            <description>&lt;p&gt;水手服&lt;/p&gt; 少女</description><pubDate>Thu, 24 Dec 2026 10:00:00 GMT</pubDate></item>
          <item><title>No link</title></item>
        </channel></rss>"""
        items = parse_bing_rss(xml)
        self.assertEqual(len(items), 1)
        self.assertEqual(items[0]["title"], "头像合集")
        self.assertEqual(items[0]["description"], "水手服 少女")
        self.assertEqual(parse_bing_rss("not xml"), [])


class ImageExtractionTests(unittest.TestCase):
    def test_extract_og_images(self):
        html = """<html><head><title>Page Title</title>
        <meta property="og:image" content="/img/cover.jpg">
        <meta name="author" content="Alice">
        <link rel="image_src" href="https://cdn.example.com/small.png">
        <script type="application/ld+json">{"image": [{"url": "https://cdn.example.com/ld.jpg"}]}</script>
        </head><body>
        <img src="/logo.png"><img data-src="/pic1.jpg"><img src="data:image/png;base64,xxx">
        </body></html>"""
        res = extract_og_images(html, "https://example.com/p/1")
        self.assertEqual(res["title"], "Page Title")
        self.assertEqual(res["author"], "Alice")
        self.assertIn("https://example.com/img/cover.jpg", res["images"])
        self.assertIn("https://cdn.example.com/small.png", res["images"])
        self.assertIn("https://cdn.example.com/ld.jpg", res["images"])
        self.assertIn("https://example.com/pic1.jpg", res["images"])
        self.assertFalse(any("logo" in u or "data:" in u for u in res["images"]))

    def test_fxtwitter_parser_and_platform_mapping(self):
        payload = {
            "tweet": {
                "id": "1888888888888888888",
                "text": "sailor uniform https://pbs.twimg.com/media/abc.jpg",
                "created_at": "Thu Dec 24 2026",
                "author": {"name": "Artist", "screen_name": "artist"},
                "media": {
                    "photos": [{"url": "https://pbs.twimg.com/media/photo1.jpg"}],
                    "videos": [{"url": "https://video.twimg.com/v.mp4", "thumbnail_url": "https://pbs.twimg.com/thumb.jpg"}],
                },
            }
        }
        cands = parse_fxtwitter(payload, query="sailor")
        kinds = sorted(c.kind for c in cands)
        self.assertEqual(kinds, ["image", "image", "video"])
        video = [c for c in cands if c.kind == "video"][0]
        self.assertEqual(video.video_url, "https://video.twimg.com/v.mp4")
        self.assertEqual(video.author, "Artist")
        self.assertIn("x.com/artist/status/1888888888888888888", video.page_url)
        self.assertEqual(_platform_for_url("https://x.com/a/status/1"), "twitter")
        self.assertEqual(_platform_for_url("https://tieba.baidu.com/p/1"), "tieba")
        self.assertEqual(_platform_for_url("https://example.org/a"), "web")


class DouyinParserTests(unittest.TestCase):
    def _router_html(self, item: dict) -> str:
        import json
        router = {"loaderData": {"video_(id)/page": {"videoInfoRes": {"item_list": [item]}}}}
        return "<html><script>window._ROUTER_DATA = " + json.dumps(router, ensure_ascii=False) + ";</script></html>"

    def test_share_page_image_album(self):
        item = {
            "desc": "水手服女头",
            "author": {"nickname": "作者甲"},
            "create_time": 1766500000,
            "images": [
                {"url_list": ["https://p3.douyinpic.com/a1.webp"]},
                {"url_list": ["https://p3.douyinpic.com/a2.webp"]},
            ],
        }
        parsed = parse_douyin_share_html(self._router_html(item))
        self.assertEqual(parsed["desc"], "水手服女头")
        cands = parse_douyin_item(parsed, "7352090000000000000")
        self.assertEqual(len(cands), 2)
        self.assertTrue(all(c.kind == "image" and c.platform == "douyin" for c in cands))
        self.assertEqual(cands[1].page_url, "https://www.douyin.com/note/7352090000000000000")
        self.assertEqual(cands[1].author, "作者甲")

    def test_share_page_video(self):
        item = {
            "desc": "视频作品",
            "author": {"nickname": "作者乙"},
            "video": {
                "cover": {"url_list": ["http://p3.douyinpic.com/cover.jpeg"]},
                "play_addr": {"url_list": ["http://v3.douyinvod.com/play.mp4"]},
                "duration": 15300,
            },
        }
        parsed = parse_douyin_share_html(self._router_html(item))
        cands = parse_douyin_item(parsed, "7352090000000000001")
        self.assertEqual(len(cands), 1)
        c = cands[0]
        self.assertEqual(c.kind, "video")
        self.assertEqual(c.video_url, "https://v3.douyinvod.com/play.mp4")
        self.assertEqual(c.image_url, "https://p3.douyinpic.com/cover.jpeg")
        self.assertAlmostEqual(c.extra["duration"], 15.3)
        self.assertEqual(c.page_url, "https://www.douyin.com/video/7352090000000000001")

    def test_extract_aweme_ids(self):
        text = "https://www.douyin.com/video/7352090000000000002 and /share/video/7352090000000000003 and id 7352090000000000002"
        ids = extract_aweme_ids(text)
        self.assertEqual(ids, ["7352090000000000002", "7352090000000000003"])


if __name__ == "__main__":
    unittest.main()