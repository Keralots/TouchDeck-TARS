"""Conversation memory.

SQLite, one row per turn, keyed by device. Deliberately boring: the interesting
memory work (summarisation, long-term recall) sits on top of this later.
"""

from __future__ import annotations

import asyncio
import sqlite3
from pathlib import Path

_SCHEMA = """
CREATE TABLE IF NOT EXISTS turns (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    device_id  TEXT NOT NULL,
    role       TEXT NOT NULL,
    content    TEXT NOT NULL,
    created_at REAL NOT NULL DEFAULT (julianday('now'))
);
CREATE INDEX IF NOT EXISTS turns_by_device ON turns (device_id, id DESC);
"""


class Memory:
    def __init__(self, path: str | Path) -> None:
        self._path = Path(path)
        self._path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = asyncio.Lock()
        self._connection = sqlite3.connect(self._path, check_same_thread=False)
        self._connection.executescript(_SCHEMA)
        self._connection.commit()

    async def append(self, device_id: str, role: str, content: str) -> None:
        async with self._lock:
            await asyncio.to_thread(self._append, device_id, role, content)

    def _append(self, device_id: str, role: str, content: str) -> None:
        self._connection.execute(
            "INSERT INTO turns (device_id, role, content) VALUES (?, ?, ?)",
            (device_id, role, content),
        )
        self._connection.commit()

    async def recent(self, device_id: str, limit: int) -> list[dict[str, str]]:
        async with self._lock:
            rows = await asyncio.to_thread(self._recent, device_id, limit)
        return [{"role": role, "content": content} for role, content in rows]

    def _recent(self, device_id: str, limit: int) -> list[tuple[str, str]]:
        cursor = self._connection.execute(
            "SELECT role, content FROM turns WHERE device_id = ? "
            "ORDER BY id DESC LIMIT ?",
            (device_id, limit),
        )
        return list(reversed(cursor.fetchall()))

    async def forget(self, device_id: str) -> int:
        async with self._lock:
            return await asyncio.to_thread(self._forget, device_id)

    def _forget(self, device_id: str) -> int:
        cursor = self._connection.execute(
            "DELETE FROM turns WHERE device_id = ?", (device_id,)
        )
        self._connection.commit()
        return cursor.rowcount

    def close(self) -> None:
        self._connection.close()
