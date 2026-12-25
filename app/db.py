"""SQLite storage layer (stdlib sqlite3, WAL, thread-safe per-call connections)."""
from __future__ import annotations

import json
import sqlite3
import time
import uuid
from pathlib import Path
from typing import Any, Iterable, Optional

from .config import DEFAULT_SETTINGS, SECRET_MASK, SECRET_SETTING_KEYS

SCHEMA = """
CREATE TABLE IF NOT EXISTS settings (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL,
    updated_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS tasks (
    id TEXT PRIMARY KEY,
    title TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'queued',
    progress REAL NOT NULL DEFAULT 0,
    stage TEXT NOT NULL DEFAULT '',
    image_path TEXT NOT NULL,
    asset_id TEXT DEFAULT '',
    image_url TEXT DEFAULT '',
    image_meta TEXT NOT NULL DEFAULT '{}',
    options TEXT NOT NULL DEFAULT '{}',
    stats TEXT NOT NULL DEFAULT '{}',
    error TEXT NOT NULL DEFAULT '',
    cancel_requested INTEGER NOT NULL DEFAULT 0,
    created_at REAL NOT NULL,
    started_at REAL,
    finished_at REAL
);
CREATE INDEX IF NOT EXISTS idx_tasks_status ON tasks(status, created_at);
CREATE TABLE IF NOT EXISTS logs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    task_id TEXT NOT NULL,
    ts REAL NOT NULL,
    level TEXT NOT NULL DEFAULT 'info',
    message TEXT NOT NULL,
    data TEXT NOT NULL DEFAULT '{}'
);
CREATE INDEX IF NOT EXISTS idx_logs_task ON logs(task_id, id);
CREATE TABLE IF NOT EXISTS candidates (
    id TEXT PRIMARY KEY,
    task_id TEXT NOT NULL,
    platform TEXT NOT NULL,
    kind TEXT NOT NULL DEFAULT 'image',
    title TEXT NOT NULL DEFAULT '',
    page_url TEXT NOT NULL DEFAULT '',
    image_url TEXT NOT NULL DEFAULT '',
    thumb_url TEXT NOT NULL DEFAULT '',
    video_url TEXT NOT NULL DEFAULT '',
    author TEXT NOT NULL DEFAULT '',
    published_at TEXT NOT NULL DEFAULT '',
    query TEXT NOT NULL DEFAULT '',
    score REAL NOT NULL DEFAULT 0,
    subscores TEXT NOT NULL DEFAULT '{}',
    status TEXT NOT NULL DEFAULT 'seen',
    download_path TEXT NOT NULL DEFAULT '',
    screenshot_path TEXT NOT NULL DEFAULT '',
    timestamp_sec REAL,
    duration_sec REAL,
    raw TEXT NOT NULL DEFAULT '{}',
    created_at REAL NOT NULL,
    UNIQUE(task_id, platform, page_url, image_url, video_url)
);
CREATE INDEX IF NOT EXISTS idx_candidates_task_score ON candidates(task_id, score DESC);
CREATE INDEX IF NOT EXISTS idx_candidates_task_status ON candidates(task_id, status);
CREATE TABLE IF NOT EXISTS hits (
    id TEXT PRIMARY KEY,
    task_id TEXT NOT NULL,
    candidate_id TEXT NOT NULL,
    platform TEXT NOT NULL,
    kind TEXT NOT NULL DEFAULT 'image',
    score REAL NOT NULL,
    page_url TEXT NOT NULL DEFAULT '',
    image_url TEXT NOT NULL DEFAULT '',
    video_url TEXT NOT NULL DEFAULT '',
    author TEXT NOT NULL DEFAULT '',
    title TEXT NOT NULL DEFAULT '',
    timestamp_sec REAL,
    screenshot_path TEXT NOT NULL DEFAULT '',
    local_path TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL DEFAULT 'verified',
    created_at REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_hits_task ON hits(task_id, score DESC);
"""

JSON_COLUMNS = {"image_meta", "options", "stats", "data", "subscores", "raw"}


def _dumps(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


def _loads(raw: Any, default: Any) -> Any:
    if raw is None or raw == "":
        return default
    if not isinstance(raw, str):
        return raw
    try:
        return json.loads(raw)
    except Exception:
        return default


class Database:
    def __init__(self, db_path: Path | str):
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._init_db()

    def connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(str(self.db_path), timeout=30.0, check_same_thread=False)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA busy_timeout=30000")
        conn.execute("PRAGMA foreign_keys=ON")
        return conn

    def _init_db(self) -> None:
        with self.connect() as conn:
            conn.execute("PRAGMA journal_mode=WAL")
            conn.execute("PRAGMA synchronous=NORMAL")
            conn.executescript(SCHEMA)

    # ------------------------------------------------------------------ settings
    def get_settings(self, masked: bool = False) -> dict:
        result = dict(DEFAULT_SETTINGS)
        with self.connect() as conn:
            rows = conn.execute("SELECT key, value FROM settings").fetchall()
        for row in rows:
            try:
                result[row["key"]] = json.loads(row["value"])
            except Exception:
                result[row["key"]] = row["value"]
        if masked:
            for key in SECRET_SETTING_KEYS:
                if result.get(key):
                    result[key] = SECRET_MASK
                else:
                    result[key] = ""
        return result

    def update_settings(self, values: dict) -> dict:
        current = self.get_settings(masked=False)
        now = time.time()
        with self.connect() as conn:
            for key, value in values.items():
                if key not in DEFAULT_SETTINGS:
                    continue
                if key in SECRET_SETTING_KEYS:
                    if value is None or value == "" or value == SECRET_MASK:
                        continue
                if isinstance(value, str) and key in {
                    "default_keywords",
                    "booru_tags",
                    "dork_sites",
                    "user_agent",
                    "proxy_url",
                    "log_file_name",
                    "vision_api_base",
                    "vision_model",
                }:
                    value = value.strip()
                conn.execute(
                    "INSERT INTO settings(key, value, updated_at) VALUES(?,?,?) "
                    "ON CONFLICT(key) DO UPDATE SET value=excluded.value, updated_at=excluded.updated_at",
                    (key, _dumps(value), now),
                )
        return self.get_settings(masked=True)

    def clear_setting(self, key: str) -> None:
        if key not in SECRET_SETTING_KEYS:
            return
        with self.connect() as conn:
            conn.execute(
                "INSERT INTO settings(key, value, updated_at) VALUES(?,?,?) "
                "ON CONFLICT(key) DO UPDATE SET value=excluded.value, updated_at=excluded.updated_at",
                (key, _dumps(""), time.time()),
            )

    # ------------------------------------------------------------------ tasks
    def create_task(
        self,
        *,
        title: str,
        image_path: str,
        asset_id: str = "",
        image_url: str = "",
        image_meta: Optional[dict] = None,
        options: Optional[dict] = None,
        status: str = "queued",
    ) -> dict:
        task_id = uuid.uuid4().hex
        now = time.time()
        with self.connect() as conn:
            conn.execute(
                """INSERT INTO tasks(id, title, status, progress, stage, image_path, asset_id, image_url,
                       image_meta, options, stats, created_at)
                   VALUES(?,?,?,?,?,?,?,?,?,?,?,?)""",
                (
                    task_id,
                    title,
                    status,
                    0.0,
                    "排队中",
                    image_path,
                    asset_id,
                    image_url,
                    _dumps(image_meta or {}),
                    _dumps(options or {}),
                    _dumps({}),
                    now,
                ),
            )
        return self.get_task(task_id)

    def _task_row_to_dict(self, row: sqlite3.Row) -> dict:
        data = dict(row)
        for col in ("image_meta", "options", "stats"):
            data[col] = _loads(data.get(col), {})
        return data

    def get_task(self, task_id: str) -> Optional[dict]:
        with self.connect() as conn:
            row = conn.execute("SELECT * FROM tasks WHERE id=?", (task_id,)).fetchone()
        return self._task_row_to_dict(row) if row else None

    def list_tasks(self, limit: int = 50, offset: int = 0, status: Optional[str] = None) -> dict:
        where = "WHERE t.status=?" if status else ""
        params: list = [status] if status else []
        with self.connect() as conn:
            total = conn.execute(f"SELECT COUNT(*) AS n FROM tasks t {where}", params).fetchone()["n"]
            rows = conn.execute(
                f"""SELECT t.*,
                    (SELECT COUNT(*) FROM hits h WHERE h.task_id=t.id) AS hits_count,
                    (SELECT COUNT(*) FROM candidates c WHERE c.task_id=t.id AND c.status='suspect') AS suspects_count
                    FROM tasks t {where} ORDER BY t.created_at DESC LIMIT ? OFFSET ?""",
                params + [limit, offset],
            ).fetchall()
        items = []
        for row in rows:
            d = self._task_row_to_dict(row)
            items.append(d)
        return {"items": items, "total": total, "limit": limit, "offset": offset}

    def update_task(self, task_id: str, **fields: Any) -> None:
        if not fields:
            return
        allowed = {
            "title",
            "status",
            "progress",
            "stage",
            "image_path",
            "image_url",
            "image_meta",
            "options",
            "stats",
            "error",
            "cancel_requested",
            "started_at",
            "finished_at",
        }
        cols, vals = [], []
        for k, v in fields.items():
            if k not in allowed:
                continue
            cols.append(f"{k}=?")
            vals.append(_dumps(v) if k in JSON_COLUMNS else v)
        if not cols:
            return
        vals.append(task_id)
        with self.connect() as conn:
            conn.execute(f"UPDATE tasks SET {', '.join(cols)} WHERE id=?", vals)

    def fail_interrupted_tasks(self) -> int:
        now = time.time()
        with self.connect() as conn:
            cur = conn.execute(
                """UPDATE tasks SET status='failed', error=?, finished_at=?, stage='服务重启中断'
                   WHERE status='running'""",
                ("服务重启中断，可点击重试", now),
            )
            return cur.rowcount

    def claim_next_task(self) -> Optional[dict]:
        with self.connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            row = conn.execute(
                "SELECT * FROM tasks WHERE status='queued' AND cancel_requested=0 ORDER BY created_at ASC LIMIT 1"
            ).fetchone()
            if not row:
                conn.commit()
                return None
            now = time.time()
            conn.execute(
                "UPDATE tasks SET status='running', started_at=COALESCE(started_at, ?), progress=1, stage='初始化' WHERE id=?",
                (now, row["id"]),
            )
            conn.commit()
        return self.get_task(row["id"])

    def add_log(self, task_id: str, level: str, message: str, data: Optional[dict] = None) -> None:
        with self.connect() as conn:
            conn.execute(
                "INSERT INTO logs(task_id, ts, level, message, data) VALUES(?,?,?,?,?)",
                (task_id, time.time(), level, str(message), _dumps(data or {})),
            )

    def get_logs(self, task_id: str, limit: int = 300, offset: int = 0) -> list[dict]:
        with self.connect() as conn:
            rows = conn.execute(
                "SELECT * FROM logs WHERE task_id=? ORDER BY id DESC LIMIT ? OFFSET ?",
                (task_id, limit, offset),
            ).fetchall()
        out = []
        for row in reversed(rows):
            d = dict(row)
            d["data"] = _loads(d.get("data"), {})
            out.append(d)
        return out

    # ------------------------------------------------------------------ candidates
    def add_candidate(self, task_id: str, candidate: dict, *, score: float = 0.0, subscores: Optional[dict] = None,
                      status: str = "seen", download_path: str = "", screenshot_path: str = "",
                      timestamp_sec: Optional[float] = None, duration_sec: Optional[float] = None) -> dict:
        cid = candidate.get("id") or uuid.uuid4().hex
        raw = candidate.get("raw") or {
            "source": candidate.get("source", ""),
            "extra": candidate.get("extra", {}),
            "external_id": candidate.get("external_id", ""),
        }
        with self.connect() as conn:
            try:
                conn.execute(
                    """INSERT INTO candidates(id, task_id, platform, kind, title, page_url, image_url, thumb_url,
                           video_url, author, published_at, query, score, subscores, status, download_path,
                           screenshot_path, timestamp_sec, duration_sec, raw, created_at)
                       VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                    (
                        cid,
                        task_id,
                        candidate.get("platform", ""),
                        candidate.get("kind", "image"),
                        (candidate.get("title") or "")[:500],
                        candidate.get("page_url", ""),
                        candidate.get("image_url", ""),
                        candidate.get("thumb_url", ""),
                        candidate.get("video_url", ""),
                        candidate.get("author", ""),
                        str(candidate.get("published_at", "") or ""),
                        candidate.get("query", ""),
                        float(score),
                        _dumps(subscores or {}),
                        status,
                        download_path,
                        screenshot_path,
                        timestamp_sec,
                        duration_sec,
                        _dumps(raw),
                        time.time(),
                    ),
                )
            except sqlite3.IntegrityError:
                row = conn.execute(
                    "SELECT * FROM candidates WHERE task_id=? AND platform=? AND page_url=? AND image_url=? AND video_url=?",
                    (task_id, candidate.get("platform", ""), candidate.get("page_url", ""),
                     candidate.get("image_url", ""), candidate.get("video_url", "")),
                ).fetchone()
                if row:
                    return self._candidate_row_to_dict(row)
                raise
        with self.connect() as conn:
            row = conn.execute("SELECT * FROM candidates WHERE id=?", (cid,)).fetchone()
        return self._candidate_row_to_dict(row)

    def _candidate_row_to_dict(self, row: sqlite3.Row) -> dict:
        d = dict(row)
        d["subscores"] = _loads(d.get("subscores"), {})
        d["raw"] = _loads(d.get("raw"), {})
        return d

    def get_candidate(self, cid: str) -> Optional[dict]:
        with self.connect() as conn:
            row = conn.execute("SELECT * FROM candidates WHERE id=?", (cid,)).fetchone()
        return self._candidate_row_to_dict(row) if row else None

    def update_candidate(self, cid: str, **fields: Any) -> None:
        allowed = {"title", "author", "published_at", "page_url", "image_url", "video_url", "score", "subscores",
                   "status", "download_path", "screenshot_path", "timestamp_sec", "duration_sec", "raw"}
        cols, vals = [], []
        for k, v in fields.items():
            if k not in allowed:
                continue
            cols.append(f"{k}=?")
            vals.append(_dumps(v) if k in {"subscores", "raw"} else v)
        if not cols:
            return
        vals.append(cid)
        with self.connect() as conn:
            conn.execute(f"UPDATE candidates SET {', '.join(cols)} WHERE id=?", vals)

    def list_candidates(self, task_id: str, status: Optional[str] = None, kind: Optional[str] = None,
                        limit: int = 200, offset: int = 0, min_score: Optional[float] = None) -> dict:
        clauses = ["task_id=?"]
        params: list = [task_id]
        if status:
            clauses.append("status=?")
            params.append(status)
        if kind:
            clauses.append("kind=?")
            params.append(kind)
        if min_score is not None:
            clauses.append("score>=?")
            params.append(min_score)
        where = " AND ".join(clauses)
        with self.connect() as conn:
            total = conn.execute(f"SELECT COUNT(*) AS n FROM candidates WHERE {where}", params).fetchone()["n"]
            rows = conn.execute(
                f"SELECT * FROM candidates WHERE {where} ORDER BY score DESC, created_at DESC LIMIT ? OFFSET ?",
                params + [limit, offset],
            ).fetchall()
        return {"items": [self._candidate_row_to_dict(r) for r in rows], "total": total}

    # ------------------------------------------------------------------ hits
    def add_hit(self, task_id: str, candidate_id: str, candidate: dict, *, score: float,
                kind: str = "image", timestamp_sec: Optional[float] = None,
                screenshot_path: str = "", local_path: str = "", status: str = "verified") -> dict:
        hid = uuid.uuid4().hex
        with self.connect() as conn:
            conn.execute(
                """INSERT INTO hits(id, task_id, candidate_id, platform, kind, score, page_url, image_url,
                       video_url, author, title, timestamp_sec, screenshot_path, local_path, status, created_at)
                   VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                (
                    hid,
                    task_id,
                    candidate_id,
                    candidate.get("platform", ""),
                    kind,
                    float(score),
                    candidate.get("page_url", ""),
                    candidate.get("image_url", ""),
                    candidate.get("video_url", ""),
                    candidate.get("author", ""),
                    (candidate.get("title") or "")[:500],
                    timestamp_sec,
                    screenshot_path,
                    local_path,
                    status,
                    time.time(),
                ),
            )
        with self.connect() as conn:
            row = conn.execute("SELECT * FROM hits WHERE id=?", (hid,)).fetchone()
        return dict(row)

    def list_hits(self, task_id: str, limit: int = 200) -> list[dict]:
        with self.connect() as conn:
            rows = conn.execute(
                "SELECT * FROM hits WHERE task_id=? ORDER BY score DESC, created_at DESC LIMIT ?",
                (task_id, limit),
            ).fetchall()
        return [dict(r) for r in rows]

    def list_videos(self, task_id: str, limit: int = 200) -> list[dict]:
        with self.connect() as conn:
            rows = conn.execute(
                "SELECT * FROM candidates WHERE task_id=? AND kind='video' ORDER BY score DESC LIMIT ?",
                (task_id, limit),
            ).fetchall()
        return [self._candidate_row_to_dict(r) for r in rows]

    def counts(self) -> dict:
        with self.connect() as conn:
            tasks = conn.execute("SELECT COUNT(*) AS n FROM tasks").fetchone()["n"]
            hits = conn.execute("SELECT COUNT(*) AS n FROM hits").fetchone()["n"]
            running = conn.execute("SELECT COUNT(*) AS n FROM tasks WHERE status='running'").fetchone()["n"]
        return {"tasks": tasks, "hits": hits, "running": running}

    def get_task_detail(self, task_id: str) -> Optional[dict]:
        task = self.get_task(task_id)
        if not task:
            return None
        hits = self.list_hits(task_id)
        suspects = self.list_candidates(task_id, status="suspect", limit=120)["items"]
        candidates = self.list_candidates(task_id, min_score=0.0, limit=200)["items"]
        videos = self.list_videos(task_id, limit=100)
        logs = self.get_logs(task_id, limit=250)
        return {
            "task": task,
            "hits": hits,
            "suspects": suspects,
            "candidates": candidates,
            "videos": videos,
            "logs": logs,
        }