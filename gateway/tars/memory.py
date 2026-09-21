"""Conversation memory.

SQLite, one row per turn, keyed by device. Deliberately boring: the interesting
memory work (summarisation, long-term recall) sits on top of this later.

One thing here is not boring, and it was measured. A turn that called a tool
must be replayed as a turn that called a tool -- an ``assistant`` message
carrying ``tool_calls``, followed by the ``tool`` results. Storing only the
spoken sentence collapsed tool use to nothing: with "Zapalam lampke na biurku."
in the history and no call beside it, the model concludes that saying the words
is how the job gets done, and copies itself. Measured on nine attempts per
variant: empty history 5/9, spoken-text-only history **0/9**.
"""

from __future__ import annotations

import asyncio
import json
import sqlite3
from pathlib import Path
from typing import Any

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
        self._migrate()
        self._connection.commit()

    def _migrate(self) -> None:
        """Add the tool column to databases written before tools existed."""
        columns = {
            row[1] for row in self._connection.execute("PRAGMA table_info(turns)")
        }
        if "tool_json" not in columns:
            self._connection.execute("ALTER TABLE turns ADD COLUMN tool_json TEXT")

    async def append(
        self,
        device_id: str,
        role: str,
        content: str,
        *,
        tool_calls: list[dict[str, Any]] | None = None,
        tool_call_id: str | None = None,
    ) -> None:
        extra: dict[str, Any] = {}
        if tool_calls:
            extra["tool_calls"] = tool_calls
        if tool_call_id:
            extra["tool_call_id"] = tool_call_id
        payload = json.dumps(extra, ensure_ascii=False) if extra else None
        async with self._lock:
            await asyncio.to_thread(self._append, device_id, role, content, payload)

    def _append(
        self, device_id: str, role: str, content: str, tool_json: str | None
    ) -> None:
        self._connection.execute(
            "INSERT INTO turns (device_id, role, content, tool_json) "
            "VALUES (?, ?, ?, ?)",
            (device_id, role, content, tool_json),
        )
        self._connection.commit()

    async def recent(self, device_id: str, limit: int) -> list[dict[str, Any]]:
        async with self._lock:
            rows = await asyncio.to_thread(self._recent, device_id, limit)
        return _rebuild(rows)

    def _recent(self, device_id: str, limit: int) -> list[tuple[str, str, str | None]]:
        cursor = self._connection.execute(
            "SELECT role, content, tool_json FROM turns WHERE device_id = ? "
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


def _rebuild(rows: list[tuple[str, str, str | None]]) -> list[dict[str, Any]]:
    """Turn stored rows back into chat messages, dropping broken pairs.

    ``recent`` slices by row count, and a slice can begin in the middle of a
    tool exchange -- a ``tool`` result whose ``assistant`` call fell off the top.
    Providers reject that outright, so a turn that cannot be replayed whole is
    not replayed at all. Losing one old turn beats a 400 on every request.
    """
    messages: list[dict[str, Any]] = []
    answered: set[str] = set()

    for role, content, tool_json in rows:
        extra = json.loads(tool_json) if tool_json else {}
        if role == "tool":
            call_id = extra.get("tool_call_id")
            # Only keep a result whose call is present earlier in this slice.
            if call_id in answered:
                messages.append(
                    {"role": "tool", "tool_call_id": call_id, "content": content}
                )
            continue

        message: dict[str, Any] = {"role": role, "content": content}
        calls = extra.get("tool_calls")
        if role == "assistant" and calls:
            message["tool_calls"] = calls
            # An assistant message with tool_calls may carry empty content, and
            # some providers insist on null rather than "" in that case.
            if not content:
                message["content"] = None
            answered.update(
                call.get("id") for call in calls if isinstance(call, dict)
            )
        messages.append(message)

    return _drop_unanswered(messages)


def _drop_unanswered(messages: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Remove assistant tool_calls that have no matching tool result.

    The tail of a slice is always complete -- calls and results are written
    together -- but a truncated or interrupted turn can leave a call dangling,
    and every provider rejects a call without its answer.
    """
    seen = {
        message["tool_call_id"]
        for message in messages
        if message.get("role") == "tool"
    }
    cleaned: list[dict[str, Any]] = []
    for message in messages:
        calls = message.get("tool_calls")
        if calls and not all(call.get("id") in seen for call in calls):
            stripped = {k: v for k, v in message.items() if k != "tool_calls"}
            # Without its calls the message may be empty; an empty assistant
            # turn teaches nothing, so drop it rather than replay a blank.
            if not stripped.get("content"):
                continue
            cleaned.append(stripped)
            continue
        cleaned.append(message)
    return cleaned
