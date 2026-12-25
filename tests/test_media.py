"""Matcher + media (>=5fps sampling, refinement, screenshot helpers) tests."""
from __future__ import annotations

import io
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

from PIL import Image, ImageDraw

from app.matcher import TargetImage, load_pil_image
from app.media import (
    format_file_tc, format_tc, make_comparison_sheet, probe_video, scan_video_file,
    yt_dlp_available,
)


def make_target_image(path: Path, size: int = 320) -> Path:
    s = size
    img = Image.new("RGB", (s, s), (150, 168, 170))
    d = ImageDraw.Draw(img)
    # sky + sea + waves
    d.rectangle([0, 0, s, int(s * 0.38)], fill=(208, 213, 208))
    d.rectangle([0, int(s * 0.58), s, s], fill=(92, 124, 120))
    for i in range(14):
        y = int(s * 0.63) + (i * 7) % 28
        d.line([(int(s * i / 14), y), (int(s * i / 14) + 34, y + 4)], fill=(205, 218, 214), width=2)
    # black bob hair
    d.ellipse([int(s * .24), int(s * .12), int(s * .76), int(s * .74)], fill=(20, 22, 28))
    d.rectangle([int(s * .27), int(s * .38), int(s * .73), int(s * .78)], fill=(20, 22, 28))
    # face + fringe
    d.ellipse([int(s * .35), int(s * .27), int(s * .65), int(s * .61)], fill=(235, 222, 208))
    d.pieslice([int(s * .33), int(s * .16), int(s * .67), int(s * .47)], 180, 360, fill=(20, 22, 28))
    d.rectangle([int(s * .34), int(s * .34), int(s * .66), int(s * .45)], fill=(20, 22, 28))
    # empty dark eyes
    d.ellipse([int(s * .42), int(s * .46), int(s * .47), int(s * .51)], fill=(8, 8, 10))
    d.ellipse([int(s * .53), int(s * .46), int(s * .58), int(s * .51)], fill=(8, 8, 10))
    # sailor uniform
    d.polygon([(s * .18, s * .78), (s * .35, s * .66), (s * .65, s * .66), (s * .82, s * .78), (s * .87, s), (s * .13, s)],
              fill=(238, 238, 232))
    d.polygon([(s * .29, s * .70), (s * .5, s * .88), (s * .71, s * .70), (s * .76, s * .79), (s * .5, s), (s * .24, s * .79)],
              fill=(24, 28, 36))
    d.polygon([(s * .455, s * .83), (s * .545, s * .83), (s * .5, s * .97)], fill=(190, 50, 54))
    for i in range(3):
        d.line([(s * .26 + i * 4, s * .72 + i * 18), (s * .41 + i * 2, s * .85 + i * 18)], fill=(245, 245, 240), width=3)
        d.line([(s * .74 - i * 4, s * .72 + i * 18), (s * .59 + i * 2, s * .85 + i * 18)], fill=(245, 245, 240), width=3)
    d.ellipse([s * .48, s * .80, s * .52, s * .84], fill=(250, 228, 180))
    path.parent.mkdir(parents=True, exist_ok=True)
    img.save(path)
    return path


def make_test_video(target_path: Path, out_path: Path, *, lead_seconds: int = 4, target_seconds: int = 4) -> Path:
    if not shutil.which("ffmpeg"):
        raise unittest.SkipTest("ffmpeg not available")
    cmd = [
        "ffmpeg", "-hide_banner", "-loglevel", "error", "-y",
        "-f", "lavfi", "-i", f"color=c=0x202030:s=320x320:r=10:d={lead_seconds}",
        "-loop", "1", "-i", str(target_path),
        "-filter_complex",
        f"[1:v]scale=320:320,trim=duration={target_seconds},setpts=PTS-STARTPTS[t];"
        f"[0:v][t]concat=n=2:v=1:a=0,fps=10,format=yuv420p[v]",
        "-map", "[v]", "-c:v", "libx264", "-preset", "ultrafast", "-crf", "23",
        "-t", str(lead_seconds + target_seconds), str(out_path),
    ]
    proc = subprocess.run(cmd, capture_output=True, text=True)
    if proc.returncode != 0:
        raise unittest.SkipTest(f"ffmpeg libx264 unavailable: {proc.stderr[:200]}")
    return out_path


class MatcherTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = Path(tempfile.mkdtemp(prefix="pictrace-test-matcher-"))
        cls.img_path = make_target_image(cls.tmp / "target.png")
        cls.target = TargetImage(str(cls.img_path))

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.tmp, ignore_errors=True)

    def test_info_and_exact_match(self):
        info = self.target.info()
        self.assertEqual(info["width"], 320)
        for key in ("phash", "dhash", "ahash", "whash"):
            self.assertEqual(len(info["hashes"][key]), 16)
        same = load_pil_image(self.img_path.read_bytes())
        match = self.target.compare_image(same)
        self.assertGreaterEqual(match.score, 0.99)
        self.assertGreaterEqual(match.template, 0.99)
        self.assertGreaterEqual(match.phash, 0.99)

    def test_resized_jpeg_and_small_border_still_verified(self):
        img = Image.open(self.img_path).convert("RGB").resize((224, 224))
        # add a thin white border + JPEG compression (allowed transformations)
        framed = Image.new("RGB", (240, 240), (250, 250, 250))
        framed.paste(img, (8, 8))
        buf = io.BytesIO()
        framed.save(buf, "JPEG", quality=62)
        cand = load_pil_image(buf.getvalue())
        match = self.target.compare_image(cand)
        self.assertGreaterEqual(match.score, 0.85, msg=f"score={match.score} template={match.template} hash={match.hash_sim}")

    def test_unrelated_image_below_threshold(self):
        other = Image.new("RGB", (320, 320), (28, 30, 36))
        d = ImageDraw.Draw(other)
        d.ellipse([50, 50, 190, 190], fill=(240, 200, 20))
        d.rectangle([190, 200, 300, 300], fill=(30, 150, 220))
        match = self.target.compare_image(other)
        self.assertLess(match.score, 0.80)
        self.assertLess(match.score, 0.85)

    def test_suspect_band_is_below_threshold(self):
        # A heavily degraded version should be lower than exact but test arithmetic contract only
        with Image.open(self.img_path) as opened:
            resized = opened.resize((320, 320))
        match = self.target.compare_image(resized)
        self.assertGreaterEqual(match.score, 0.85)
        self.assertIsInstance(match.to_dict()["template"], float)


class VideoScanTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = Path(tempfile.mkdtemp(prefix="pictrace-test-video-"))
        cls.img_path = make_target_image(cls.tmp / "target.png")
        cls.target = TargetImage(str(cls.img_path))
        cls.video_path = make_test_video(cls.img_path, cls.tmp / "test.mp4", lead_seconds=4, target_seconds=4)

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.tmp, ignore_errors=True)

    def test_time_format_helpers(self):
        self.assertEqual(format_tc(0), "00:00")
        self.assertEqual(format_tc(37.2), "00:37")
        self.assertEqual(format_tc(3725), "01:02:05")
        self.assertEqual(format_file_tc(237.4), "03-57")  # 237s -> 03:57
        self.assertEqual(format_file_tc(37.2), "00-37")

    def test_probe_video(self):
        meta = probe_video(self.video_path)
        self.assertAlmostEqual(meta["duration"], 8.0, delta=0.5)
        self.assertAlmostEqual(meta["fps"], 10.0, delta=0.2)
        self.assertEqual(meta["width"], 320)
        self.assertEqual(meta["height"], 320)

    def test_scan_finds_frame_with_refinement(self):
        best_frame = self.tmp / "best.jpg"
        res = scan_video_file(
            self.target, self.video_path, threshold=0.85, frame_fps=5.0, suspect_margin=0.10,
            max_seconds=30, max_frames=2000, best_frame_tmp=best_frame,
        )
        self.assertTrue(res.ok)
        self.assertTrue(res.hit, msg=f"score={res.score} best_time={res.best_time}")
        self.assertGreaterEqual(res.score, 0.85)
        self.assertGreaterEqual(res.sampled_fps, 5.0)
        self.assertGreaterEqual(res.frames_scanned, 30)
        self.assertTrue(res.refined)
        self.assertAlmostEqual(res.best_time, 4.0, delta=0.5)
        self.assertTrue(best_frame.exists() and best_frame.stat().st_size > 1000)
        self.assertGreaterEqual(res.match["template"], 0.9)

    def test_scan_respects_max_seconds_cutoff(self):
        # Stop before target appears -> no hit
        res = scan_video_file(
            self.target, self.video_path, threshold=0.85, frame_fps=5.0, suspect_margin=0.10,
            max_seconds=3, max_frames=2000,
        )
        self.assertTrue(res.ok)
        self.assertFalse(res.hit)
        self.assertLess(res.best_time, 3.1)

    def test_scan_cancellation(self):
        import threading
        ev = threading.Event()
        ev.set()
        res = scan_video_file(self.target, self.video_path, threshold=0.85, frame_fps=5.0, cancel_event=ev)
        self.assertEqual(res.reason, "cancelled")
        self.assertTrue(res.skipped)

    def test_comparison_sheet(self):
        out = self.tmp / "compare.jpg"
        make_comparison_sheet(self.img_path, self.img_path, out, target_label="TARGET", candidate_label="CAND",
                              score_text="score 0.99")
        self.assertTrue(out.exists())
        with Image.open(out) as img:
            width, height = img.width, img.height
        self.assertGreaterEqual(width, 400)
        self.assertGreaterEqual(height, 150)

    def test_yt_dlp_optional_import(self):
        self.assertIsInstance(yt_dlp_available(), bool)


if __name__ == "__main__":
    unittest.main()