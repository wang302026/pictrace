"""PictTrace configuration, defaults and runtime paths."""
from __future__ import annotations

import os
import shutil
from dataclasses import dataclass, field
from pathlib import Path


def env_bool(name: str, default: bool = False) -> bool:
    raw = os.getenv(name)
    if raw is None:
        return default
    return raw.strip().lower() in {"1", "true", "yes", "on"}


def env_int(name: str, default: int) -> int:
    try:
        return int(os.getenv(name, str(default)))
    except (TypeError, ValueError):
        return default


def env_float(name: str, default: float) -> float:
    try:
        return float(os.getenv(name, str(default)))
    except (TypeError, ValueError):
        return default


@dataclass
class AppConfig:
    base_dir: Path
    data_dir: Path
    db_path: Path
    uploads_dir: Path
    candidates_dir: Path
    hits_dir: Path
    videos_dir: Path
    frames_dir: Path
    reports_dir: Path
    logs_dir: Path
    static_dir: Path
    version: str = "1.1.0"
    auth_user: str = ""
    auth_password: str = ""
    allow_private_urls: bool = False
    ffmpeg: str = "ffmpeg"
    ffprobe: str = "ffprobe"
    ytdlp_bin: str = "yt-dlp"
    max_image_pixels: int = 80_000_000
    fields: dict = field(default_factory=dict)

    @classmethod
    def from_env(cls) -> "AppConfig":
        base_dir = Path(__file__).resolve().parent.parent
        data_dir = Path(os.getenv("PICTRACE_DATA_DIR", str(base_dir / "data"))).expanduser().resolve()
        cfg = cls(
            base_dir=base_dir,
            data_dir=data_dir,
            db_path=Path(os.getenv("PICTRACE_DB_PATH", str(data_dir / "pictrace.db"))).expanduser().resolve(),
            uploads_dir=data_dir / "uploads",
            candidates_dir=data_dir / "candidates",
            hits_dir=data_dir / "hits",
            videos_dir=data_dir / "videos",
            frames_dir=data_dir / "frames",
            reports_dir=data_dir / "reports",
            logs_dir=data_dir / "logs",
            static_dir=base_dir / "app" / "static",
            version=os.getenv("PICTRACE_VERSION", "1.1.0"),
            auth_user=os.getenv("PICTRACE_AUTH_USER", ""),
            auth_password=os.getenv("PICTRACE_AUTH_PASSWORD", ""),
            allow_private_urls=env_bool("PICTRACE_ALLOW_PRIVATE_URLS", False),
            ffmpeg=os.getenv("PICTRACE_FFMPEG") or shutil.which("ffmpeg") or "ffmpeg",
            ffprobe=os.getenv("PICTRACE_FFPROBE") or shutil.which("ffprobe") or "ffprobe",
            ytdlp_bin=os.getenv("PICTRACE_YTDLP") or shutil.which("yt-dlp") or "yt-dlp",
            max_image_pixels=env_int("PICTRACE_MAX_IMAGE_PIXELS", 80_000_000),
        )
        cfg.ensure_dirs()
        return cfg

    def ensure_dirs(self) -> None:
        for d in (
            self.data_dir,
            self.uploads_dir,
            self.candidates_dir,
            self.hits_dir,
            self.videos_dir,
            self.frames_dir,
            self.reports_dir,
            self.logs_dir,
            self.db_path.parent,
        ):
            d.mkdir(parents=True, exist_ok=True)


# Keys whose values are masked in API responses and never written to logs.
SECRET_KEYS = [
    "bilibili_cookie",
    "xiaohongshu_cookie",
    "douyin_cookie",
    "pixiv_cookie",
    "weibo_cookie",
    "twitter_cookie",
    "serpapi_key",
    "bing_visual_search_key",
    "tineye_api_key",
    "saucenao_api_key",
    "gelbooru_api_key",
    "gelbooru_user_id",
    "vision_api_key",
]

SECRET_MASK = "********"

DEFAULT_KEYWORDS = [
    # 优先使用历史命中率最高的“动漫女头”组合，其次才是泛化描述；
    # 这些词仅在图片本身没有可读文字线索时自动启用，用户无需输入。
    "水手服 黑短发 动漫女头 海边",
    "水手服 动漫女头 海边",
    "水手服 少女 海边 头像",
    "水手服 黑短发 少女 海边 插画",
    "古早动漫女头 水手服",
    "伤感女头 原图",
    "二次元女头 黑发",
    "漫截 水手服 海边",
    "氛围感女头 无水印",
    "sailor uniform black hair short hair illustration",
    "black bob hair sailor uniform girl ocean anime",
    "セーラー服 黒髪 ショート 海 イラスト",
]

DEFAULT_DORK_SITES = [
    "zhihu.com",
    "tieba.baidu.com",
    "lofter.com",
    "pinterest.com",
    "x.com",
    "reddit.com",
]

DEFAULT_SETTINGS: dict = {
    # Matching & scan
    "threshold": 0.85,
    "suspect_margin": 0.10,
    "video_enabled": True,
    "video_fps": 5.0,
    "video_max_seconds": 600,
    "video_windows": 5,
    "video_window_span": 15.0,
    "video_max_candidates_per_platform": 8,
    "video_max_total": 30,
    "max_pages": 2,
    "max_results_per_platform": 80,
    "max_queries_per_platform": 6,
    "max_note_expansions": 15,
    "expand_notes": True,
    "dork_queries_per_site": 3,
    "dork_results_per_query": 12,
    "platform_concurrency": 4,
    "download_concurrency": 8,
    "task_concurrency": 1,
    "adapter_timeout": 120,
    "video_max_frames": 6000,
    "min_store_score": 0.30,
    # Network
    "request_timeout": 20.0,
    "request_delay": 0.4,
    "download_timeout": 25.0,
    "max_download_mb": 30,
    "max_video_mb": 250,
    "proxy_url": "",
    "user_agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/122.0 Safari/537.36"
    ),
    # Platform cookies / API keys
    "bilibili_cookie": "",
    "xiaohongshu_cookie": "",
    "douyin_cookie": "",
    "pixiv_cookie": "",
    "weibo_cookie": "",
    "twitter_cookie": "",
    "serpapi_key": "",
    "bing_visual_search_key": "",
    "tineye_api_key": "",
    "saucenao_api_key": "",
    "gelbooru_api_key": "",
    "gelbooru_user_id": "",
    # Keywords & vision
    "default_keywords": "\n".join(DEFAULT_KEYWORDS),
    "booru_tags": "sailor_uniform black_hair short_hair ocean",
    "dork_sites": "\n".join(DEFAULT_DORK_SITES),
    "vision_enabled": False,
    "vision_api_base": "https://api.openai.com/v1",
    "vision_api_key": "",
    "vision_model": "",
    # Reporting
    "auto_append_log": True,
    "log_file_name": "溯源日志.md",
}

SECRET_SETTING_KEYS = set(SECRET_KEYS)


def get_config() -> AppConfig:
    return AppConfig.from_env()