"""Memory must replay a tool turn as a tool turn.

Storing only the spoken sentence taught the model that speaking is acting:
measured at 5/9 tool calls with an empty history and 0/9 with a spoken-text-only
history of the same turn. These tests pin the format that fixed it.
"""

from __future__ import annotations

import json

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
    await memory.append("dev", "user", "Zapal lampke.")
    await memory.append("dev", "assistant", "", tool_calls=CALLS)
    await memory.append("dev", "tool", "OK", tool_call_id="call_1")
    replayed = await memory.recent("dev", 10)
    assert replayed[1]["content"] is None


def test_a_result_whose_call_is_missing_is_dropped():
    """A tool result with no preceding call is a 400 from every provider.

    Slicing by exchange makes this unreachable through recent(), which is the
    point of slicing that way -- but _rebuild is the last line of defence and
    is tested directly rather than trusted."""
    from tars.memory import _rebuild

    rebuilt = _rebuild(
        [
            ("tool", "OK", json.dumps({"tool_call_id": "call_1"})),
            ("assistant", "[neutral] Gotowe.", None),
        ]
    )
    assert all(m["role"] != "tool" for m in rebuilt)
    assert rebuilt == [{"role": "assistant", "content": "[neutral] Gotowe."}]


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


# ------------------------------------------------ counting exchanges, not rows


async def test_recent_counts_exchanges_not_rows(memory):
    """A house command is three rows to a conversation's two. Counting rows
    shortened TARS's memory by a third on exactly the turns he is used for."""
    for n in range(4):
        await memory.append("dev", "user", f"Zapal lampke {n}.")
        await memory.append("dev", "assistant", "Zapalam.", tool_calls=CALLS)
        await memory.append("dev", "tool", "OK", tool_call_id="call_1")

    replayed = await memory.recent("dev", 3)
    assert [m["role"] for m in replayed].count("user") == 3
    # ...and the oldest exchange is the one that fell off, not half of one.
    assert replayed[0]["content"] == "Zapal lampke 1."


async def test_mixed_exchange_shapes_each_count_once(memory):
    await memory.append("dev", "user", "Jak leci?")
    await memory.append("dev", "assistant", "[neutral] Bywalo gorzej.")
    await memory.append("dev", "user", "Zapal lampke.")
    await memory.append("dev", "assistant", "Zapalam.", tool_calls=CALLS)
    await memory.append("dev", "tool", "OK", tool_call_id="call_1")
    await memory.append("dev", "assistant", "[neutral] Gotowe.")

    both = await memory.recent("dev", 2)
    assert [m["role"] for m in both].count("user") == 2
    assert len(both) == 6  # two rows for the chat, four for the command

    just_one = await memory.recent("dev", 1)
    assert [m["role"] for m in just_one].count("user") == 1
    assert just_one[0]["content"] == "Zapal lampke."


async def test_a_slice_always_starts_at_something_the_user_said(memory):
    """Opening mid-exchange is what orphaned a tool result from its call, and
    every provider rejects that outright."""
    for n in range(3):
        await memory.append("dev", "user", f"Pytanie {n}.")
        await memory.append("dev", "assistant", "Robie.", tool_calls=CALLS)
        await memory.append("dev", "tool", "OK", tool_call_id="call_1")

    for limit in (1, 2, 3, 5):
        replayed = await memory.recent("dev", limit)
        if replayed:
            assert replayed[0]["role"] == "user", limit


async def test_asking_for_more_than_exists_returns_everything(memory):
    await memory.append("dev", "user", "Jedno.")
    await memory.append("dev", "assistant", "Odpowiedz.")
    assert len(await memory.recent("dev", 50)) == 2


async def test_a_runaway_exchange_cannot_flood_the_prompt(memory):
    # No user row at all: without the cap this would replay the whole table.
    for n in range(200):
        await memory.append("dev", "tool", f"wynik {n}", tool_call_id="call_1")
    replayed = await memory.recent("dev", 4)
    assert len(replayed) <= 4 * 8
