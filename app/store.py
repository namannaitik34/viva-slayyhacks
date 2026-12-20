"""SQLite persistence: one JSON document per session."""

from __future__ import annotations

import sqlite3
import threading
from pathlib import Path

from .schemas import Session


class Store:
    def __init__(self, path: Path) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()
        self._db = sqlite3.connect(str(path), check_same_thread=False)
        self._db.execute(
            "CREATE TABLE IF NOT EXISTS sessions (id TEXT PRIMARY KEY, created_at REAL, data TEXT NOT NULL)"
        )
        self._db.commit()

    def save(self, s: Session) -> None:
        with self._lock:
            self._db.execute(
                "INSERT INTO sessions (id, created_at, data) VALUES (?, ?, ?) "
                "ON CONFLICT(id) DO UPDATE SET data = excluded.data",
                (s.id, s.created_at, s.model_dump_json()),
            )
            self._db.commit()

    def get(self, sid: str) -> Session | None:
        with self._lock:
            row = self._db.execute("SELECT data FROM sessions WHERE id = ?", (sid,)).fetchone()
        return Session.model_validate_json(row[0]) if row else None
