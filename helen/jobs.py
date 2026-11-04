"""Очередь задач для AI-сервера и архив фото — всё хранится на контроллере.

AI-сервер спит почти всё время, поэтому работа для него копится здесь:
  question — вопрос человека, на который встроенный эксперт уже ответил кратко,
             а подробный ответ должна дать Qwen;
  photo    — снимок растений на разбор (болезни, вредители, стресс);
  report   — ежедневный отчёт агронома.
Очередь сохраняется в JSON-файл и переживает перезагрузку контроллера.
"""
from __future__ import annotations

import itertools
import json
import os
import shutil
import threading
import time
from datetime import datetime, timezone, timedelta
from typing import List, Optional

MSK = timezone(timedelta(hours=3))
PRIORITY = {"question": 0, "photo": 1, "report": 2}   # сначала отвечаем людям


class JobQueue:
    MAX_ATTEMPTS = 3

    def __init__(self, path: Optional[str] = None):
        self.path = path
        self.lock = threading.RLock()
        self.jobs: List[dict] = []
        self._ids = itertools.count(1)
        self._load()

    # ---------- хранение ----------
    def _load(self) -> None:
        if self.path and os.path.exists(self.path):
            try:
                with open(self.path, encoding="utf-8") as f:
                    self.jobs = json.load(f)
                for j in self.jobs:
                    if j["status"] == "running":      # контроллер перезагрузился посреди работы
                        j["status"] = "queued"
                self._ids = itertools.count(max([j["id"] for j in self.jobs] + [0]) + 1)
            except (ValueError, KeyError, OSError):
                self.jobs = []

    def save(self) -> None:
        if not self.path:
            return
        with self.lock:
            done = [j for j in self.jobs if j["status"] in ("done", "failed")][-100:]
            self.jobs = [j for j in self.jobs if j["status"] not in ("done", "failed")] + done
            tmp = self.path + ".tmp"
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(self.jobs, f, ensure_ascii=False)
            os.replace(tmp, self.path)

    # ---------- операции ----------
    def add(self, kind: str, payload: dict, now: float, dedupe_key: Optional[str] = None) -> Optional[dict]:
        with self.lock:
            if dedupe_key and any(j.get("key") == dedupe_key for j in self.jobs):
                return None
            j = {"id": next(self._ids), "kind": kind, "payload": payload, "created": now,
                 "status": "queued", "attempts": 0, "result": None, "key": dedupe_key, "finished": None}
            self.jobs.append(j)
            self.save()
            return j

    def queued(self, kind: Optional[str] = None) -> List[dict]:
        with self.lock:
            return [j for j in self.jobs if j["status"] == "queued" and (kind is None or j["kind"] == kind)]

    def counts(self) -> dict:
        q = self.queued()
        return {k: sum(1 for j in q if j["kind"] == k) for k in PRIORITY}

    def oldest_age(self, now: float, exclude: str = "report") -> float:
        q = [j for j in self.queued() if j["kind"] != exclude]
        return max([now - j["created"] for j in q] + [0.0])

    def take(self) -> Optional[dict]:
        with self.lock:
            q = sorted(self.queued(), key=lambda j: (PRIORITY.get(j["kind"], 9), j["created"]))
            if not q:
                return None
            j = q[0]
            j["status"] = "running"
            j["attempts"] += 1
            return j

    def finish(self, job: dict, result, ok: bool, now: float) -> None:
        with self.lock:
            if ok:
                job["status"], job["result"] = "done", result
            else:
                job["status"] = "queued" if job["attempts"] < self.MAX_ATTEMPTS else "failed"
                job["result"] = result
            job["finished"] = now
            self.save()

    def done(self, kind: Optional[str] = None, limit: int = 20) -> List[dict]:
        with self.lock:
            d = [j for j in self.jobs if j["status"] == "done" and (kind is None or j["kind"] == kind)]
            return d[-limit:]

    def get(self, job_id: int) -> Optional[dict]:
        with self.lock:
            return next((j for j in self.jobs if j["id"] == job_id), None)


class PhotoArchive:
    """Архив снимков камеры с автоочисткой: хранит не дольше keep_days и не больше max_mb."""

    def __init__(self, directory: str, keep_days: int = 14, max_mb: int = 500):
        self.dir = directory
        self.keep_days = keep_days
        self.max_bytes = max_mb * 1024 * 1024
        self._last_mtime = 0.0
        os.makedirs(directory, exist_ok=True)

    def add_if_new(self, src: Optional[str], now: Optional[float] = None) -> Optional[str]:
        """Копирует свежий снимок камеры в архив. Возвращает путь в архиве или None, если снимок старый."""
        if not src or not os.path.exists(src):
            return None
        m = os.path.getmtime(src)
        if m <= self._last_mtime:
            return None
        self._last_mtime = m
        name = datetime.fromtimestamp(now or m, MSK).strftime("%Y%m%d_%H%M%S") + ".jpg"
        dst = os.path.join(self.dir, name)
        shutil.copyfile(src, dst)
        self.prune()
        return dst

    def files(self) -> List[str]:
        return sorted(os.path.join(self.dir, f) for f in os.listdir(self.dir) if f.endswith(".jpg"))

    def latest(self) -> Optional[str]:
        f = self.files()
        return f[-1] if f else None

    def prune(self) -> int:
        removed = 0
        files = self.files()
        limit = time.time() - self.keep_days * 86400
        for f in files:
            if os.path.getmtime(f) < limit:
                os.remove(f)
                removed += 1
        files = self.files()
        total = sum(os.path.getsize(f) for f in files)
        while files and total > self.max_bytes:
            f = files.pop(0)
            total -= os.path.getsize(f)
            os.remove(f)
            removed += 1
        return removed
