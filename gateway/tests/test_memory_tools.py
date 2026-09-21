"""Memory must replay a tool turn as a tool turn.

Storing only the spoken sentence taught the model that speaking is acting:
measured at 5/9 tool calls with an empty history and 0/9 with a spoken-text-only
history of the same turn. These tests pin the format that fixed it.
"""

from __future__ import annotations

import pytest

from tars.memory import Memory

CALLS = [
    {
        "id": "call_1",
        "type": "function",
        "function": {"name": "set_switch", "arguments": '{"device": "desk_lamp"}'},
    }
]


@pytest.fixture
def memory(tmp_path):
    store = Memory(tmp_path / "m.db")
    yield store
    store.close()


async def test_a_tool_turn_replays_with_its_call_and_result(memory):
    await memory.append("dev", "user", "Zapal lampke.")
    await memory.append("dev", "assistant", "Zapalam.", tool_calls=CALLS)
    await memory.append("dev", "tool", "OK: desk_lamp is now on", tool_call_id="call_1")

    replayed = await memory.recent("dev", 10)
    assert [m["role"] for m in replayed] == ["user", "assistant", "tool"]
    assert replayed[1]["tool_calls"] == CALLS
    assert replayed[2]["tool_call_id"] == "call_1"
    assert replayed[2]["content"] == "OK: desk_lamp is now on"


async def test_an_ordinary_turn_is_untouched(memory):
    await memory.append("dev", "user", "Jak leci?")
    await memory.append("dev", "assistant", "[neutral] Bywalo gorzej.")
    replayed = await memory.recent("dev", 10)
    assert replayed == [
        {"role": "user", "content": "Jak leci?"},
        {"role": "assistant", "content": "[neutral] Bywalo gorzej."},
    ]


async def test_a_silent_tool_turn_keeps_null_content(memory):
    # The model often calls without speaking; some providers reject "" there.
    await memory.append("dev", "assistant", "", tool_calls=CALLS)
    await memory.append("dev", "tool", "OK", tool_call_id="call_1")
    replayed = await memory.recent("dev", 10)
    assert replayed[0]["content"] is None


async def test_a_result_whose_call_fell_off_the_slice_is_dropped(memory):
    """recent() slices by row count, so a window can open mid-exchange. A tool
    result with no preceding call is a 400 from every provider."""
    await memory.append("dev", "assistant", "Zapalam.", tool_calls=CALLS)
    await memory.append("dev", "tool", "OK", tool_call_id="call_1")
    await memory.append("dev", "assistant", "[neutral] Gotowe.")

    replayed = await memory.recent("dev", 2)  # cuts the assistant call away
    assert all(m["role"] != "tool" for m in replayed)


async def test_a_call_without_its_result_is_stripped(memory):
    await memory.append("dev", "user", "Zapal lampke.")
    await memory.append("dev", "assistant", "Zapalam.", tool_calls=CALLS)
    # No tool row: the turn was interrupted before the result came back.
    replayed = await memory.recent("dev", 10)
    assert all("tool_calls" not in m for m in replayed)
    assert replayed[-1]["content"] == "Zapalam."


async def test_an_old_database_without_the_column_still_opens(tmp_path):
    import sqlite3

    path = tmp_path / "old.db"
    old = sqlite3.connect(path)
    old.executescript(
        "CREATE TABLE turns (id INTEGER PRIMARY KEY AUTOINCREMENT, "
        "device_id TEXT NOT NULL, role TEXT NOT NULL, content TEXT NOT NULL, "
        "created_at REAL NOT NULL DEFAULT (julianday('now')));"
    )
    old.execute("INSERT INTO turns (device_id, role, content) VALUES (?,?,?)",
                ("dev", "user", "stary wpis"))
    old.commit()
    old.close()

    store = Memory(path)
    try:
        replayed = await store.recent("dev", 10)
        assert replayed == [{"role": "user", "content": "stary wpis"}]
        await store.append("dev", "assistant", "nowy", tool_calls=CALLS)
    finally:
        store.close()
