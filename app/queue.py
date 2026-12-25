"""In-process task queue: SQLite-backed dispatcher + daemon workers with cancellation."""
from __future__ import annotations

import copy
import threading
import time
import traceback
from pathlib import Path
from typing import Optional

from .config import AppConfig
from .db import Database
from .pipeline import Pipeline


class TaskQueue:
    def __init__(self, db: Database, config: AppConfig):
        self.db = db
        self.config = config
        self._stop = threading.Event()
        self._wake = threading.Event()
        self._thread: Optional[threading.Thread] = None
        self._active: dict[str, threading.Thread] = {}
        self._cancel_events: dict[str, threading.Event] = {}
        self._lock = threading.Lock()

    def start(self) -> None:
        if self._thread and self._thread.is_alive():
            return
        try:
            n = self.db.fail_interrupted_tasks()
            if n:
                self.db.add_log("system", "warning", f"检测到 {n} 个上次运行中断的任务，已标记为失败，可手动重试")
        except Exception:
            pass
        self._stop.clear()
        self._thread = threading.Thread(target=self._dispatch_loop, name="pictrace-dispatcher", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        self._wake.set()
        with self._lock:
            for ev in self._cancel_events.values():
                ev.set()
        if self._thread:
            self._thread.join(timeout=3.0)

    def wake(self) -> None:
        self._wake.set()

    def _dispatch_loop(self) -> None:
        while not self._stop.is_set():
            try:
                settings = self.db.get_settings(masked=False)
                max_conc = max(1, min(4, int(settings.get("task_concurrency", 1) or 1)))
                while not self._stop.is_set():
                    with self._lock:
                        if len(self._active) >= max_conc:
                            break
                    task = self.db.claim_next_task()
                    if not task:
                        break
                    self._spawn(task)
            except Exception:
                self.db.add_log("system", "error", f"调度器异常: {traceback.format_exc(limit=4)}")
            self._wake.wait(timeout=0.7)
            self._wake.clear()

    def _spawn(self, task: dict) -> None:
        task_id = task["id"]
        ev = threading.Event()
        with self._lock:
            self._cancel_events[task_id] = ev
        t = threading.Thread(target=self._run_task, args=(task_id, ev), name=f"pictrace-{task_id[:6]}", daemon=True)
        with self._lock:
            self._active[task_id] = t
        t.start()

    def _run_task(self, task_id: str, ev: threading.Event) -> None:
        try:
            Pipeline(self.db, self.config).run(task_id, ev)
        except Exception:
            try:
                self.db.add_log(task_id, "error", f"worker 异常: {traceback.format_exc(limit=5)}")
                self.db.update_task(task_id, status="failed", stage="失败", error="worker 异常",
                                    finished_at=time.time())
            except Exception:
                pass
        finally:
            with self._lock:
                self._active.pop(task_id, None)
                self._cancel_events.pop(task_id, None)
            self._wake.set()

    def cancel(self, task_id: str) -> dict:
        task = self.db.get_task(task_id)
        if not task:
            return {"ok": False, "error": "任务不存在"}
        if task["status"] == "queued":
            self.db.update_task(task_id, status="cancelled", stage="已取消", finished_at=time.time(),
                                cancel_requested=1)
            self.db.add_log(task_id, "warning", "任务在排队阶段被取消")
            return {"ok": True, "status": "cancelled"}
        if task["status"] == "running":
            with self._lock:
                ev = self._cancel_events.get(task_id)
            if ev:
                ev.set()
                self.db.update_task(task_id, cancel_requested=1, stage="正在取消…")
                self.db.add_log(task_id, "warning", "收到取消请求，将在当前步骤后停止")
                return {"ok": True, "status": "cancelling"}
            return {"ok": False, "error": "任务正在运行但未找到取消句柄"}
        return {"ok": False, "error": f"任务状态为 {task['status']}，无法取消"}

    def retry(self, task_id: str) -> Optional[dict]:
        old = self.db.get_task(task_id)
        if not old:
            return None
        options = copy.deepcopy(old.get("options") or {})
        new_task = self.db.create_task(
            title=old.get("title") or "未命名任务",
            image_path=old["image_path"],
            asset_id=old.get("asset_id") or "",
            image_url=old.get("image_url") or "",
            image_meta=old.get("image_meta") or {},
            options=options,
            status="queued",
        )
        self.db.add_log(new_task["id"], "info", f"由任务 {old['id'][:8]} 重试创建")
        self.wake()
        return new_task

    def active_count(self) -> int:
        with self._lock:
            return len(self._active)