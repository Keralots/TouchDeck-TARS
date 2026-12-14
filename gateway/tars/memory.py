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

# Ceiling on rows per remembered exchange, so a malformed run of history cannot
# pull an unbounded number of rows into a prompt. Eight is generous: a normal
# exchange is two rows and a house command three or four.
_ROWS_PER_EXCHANGE_CAP = 8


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
        """The last ``limit`` exchanges, counted in things the user said.

        Not rows. An ordinary exchange is two rows, but one that touched the
        house is three or more -- what was said, the calls, and a result per
        call -- so counting rows quietly shortened TARS's memory by a third on
        exactly the turns house control is used for.

        Walking back to a user message also means a slice can no longer open in
        the middle of an exchange, which is what orphaned a tool result from
        its call.
        """
        cursor = self._connection.execute(
            "SELECT role, content, tool_json FROM turns WHERE device_id = ? "
            "ORDER BY id DESC",
            (device_id,),
        )
        collected: list[tuple[str, str, str | None]] = []
        # Rows are read newest first, so an exchange arrives backwards and is
        # only known to be whole when its user message shows up. Holding them
        # here until then is what stops a cut leaving a tool result behind
        # without the call it answers.
        pending: list[tuple[str, str, str | None]] = []
        exchanges = 0
        for row in cursor:
            pending.append(row)
            if row[0] == "user":
                exchanges += 1
                if exchanges > limit:
                    break
                collected.extend(pending)
                pending = []
            # A runaway exchange -- many tool calls, or history with no user
            # message in it -- must not drag the whole table into a prompt.
            if len(collected) + len(pending) >= limit * _ROWS_PER_EXCHANGE_CAP:
                break
        cursor.close()
        # Whatever is still pending belongs to an exchange that did not fit.
        return list(reversed(collected))

    async def forget(self, device_id: str) -> int:
        async with self._lock:
            return await asyncio.to_thread(self._forget, device_id)

    def _forget(self, device_id: str) -> int:
        cursor = self._connection.execute(
            "DELETE FROM turns WHERE device_id = ?", (device_id,)
        )
        self._connection.commit()
        return cursor.rowcount

    async def devices(self) -> list[dict[str, Any]]:
        """Every memory id with its row count and last write, newest first."""
        async with self._lock:
            rows = await asyncio.to_thread(
                lambda: self._connection.execute(
                    "SELECT device_id, COUNT(*), MAX(created_at) FROM turns "
                    "GROUP BY device_id ORDER BY MAX(created_at) DESC"
                ).fetchall()
            )
        return [
            {"device_id": d, "rows": n, "last": _unix(last)} for d, n, last in rows
        ]

    async def transcript(self, device_id: str, limit: int) -> list[dict[str, Any]]:
        """The last ``limit`` rows as stored, oldest first, for reading."""
        async with self._lock:
            rows = await asyncio.to_thread(
                lambda: self._connection.execute(
                    "SELECT role, content, created_at, tool_json FROM turns "
                    "WHERE device_id = ? ORDER BY id DESC LIMIT ?",
                    (device_id, limit),
                ).fetchall()
            )
        return [
            {"role": role, "content": content, "time": _unix(at), "tool": bool(tool)}
            for role, content, at, tool in reversed(rows)
        ]

    def close(self) -> None:
        self._connection.close()


def _unix(julian_day: float | None) -> float | None:
    return None if julian_day is None else (julian_day - 2440587.5) * 86400.0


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
