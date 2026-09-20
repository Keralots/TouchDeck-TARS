"""The MCP client is how the servos will be driven later; hold it to that bar."""

from __future__ import annotations

import asyncio

import pytest

from tars.mcp import McpClient, McpError


def make_client(timeout: float = 0.2):
    sent: list[dict] = []

    async def send(payload: dict) -> None:
        sent.append(payload)

    return McpClient(send, label="test", timeout=timeout), sent


@pytest.mark.asyncio
async def test_request_resolves_on_matching_id():
    client, sent = make_client()
    task = asyncio.create_task(client.request("initialize"))
    await asyncio.sleep(0)

    assert sent[0]["jsonrpc"] == "2.0"
    assert sent[0]["method"] == "initialize"
    client.handle({"jsonrpc": "2.0", "id": sent[0]["id"], "result": {"ok": True}})
    assert await task == {"ok": True}


@pytest.mark.asyncio
async def test_error_replies_raise():
    client, sent = make_client()
    task = asyncio.create_task(client.request("tools/call"))
    await asyncio.sleep(0)
    client.handle(
        {"jsonrpc": "2.0", "id": sent[0]["id"], "error": {"message": "nope"}}
    )
    with pytest.raises(McpError):
        await task


@pytest.mark.asyncio
async def test_silence_times_out_rather_than_hanging():
    client, _ = make_client(timeout=0.05)
    with pytest.raises(McpError, match="timed out"):
        await client.request("tools/list")


@pytest.mark.asyncio
async def test_stray_reply_is_ignored():
    client, _ = make_client()
    # A late reply to a request that already timed out must not explode.
    client.handle({"jsonrpc": "2.0", "id": 999, "result": {}})


@pytest.mark.asyncio
async def test_tools_list_follows_pagination():
    client, sent = make_client()
    task = asyncio.create_task(client.list_tools())
    await asyncio.sleep(0)
    client.handle({
        "jsonrpc": "2.0", "id": sent[0]["id"],
        "result": {"tools": [{"name": "a"}], "nextCursor": "more"},
    })
    await asyncio.sleep(0)
    client.handle({
        "jsonrpc": "2.0", "id": sent[1]["id"], "result": {"tools": [{"name": "b"}]},
    })
    assert sorted(await task) == ["a", "b"]
    assert sent[1]["params"]["cursor"] == "more"


@pytest.mark.asyncio
async def test_user_only_tools_are_requested():
    # self.screen.snapshot is marked [user] in the firmware and is hidden
    # unless withUserTools is set; we want it for iterating on the display.
    client, sent = make_client()
    task = asyncio.create_task(client.list_tools())
    await asyncio.sleep(0)
    assert sent[0]["params"]["withUserTools"] is True
    client.handle({"jsonrpc": "2.0", "id": sent[0]["id"], "result": {"tools": []}})
    await task


@pytest.mark.asyncio
async def test_user_tools_can_be_left_out():
    client, sent = make_client()
    task = asyncio.create_task(client.list_tools(with_user_tools=False))
    await asyncio.sleep(0)
    assert sent[0].get("params") is None
    client.handle({"jsonrpc": "2.0", "id": sent[0]["id"], "result": {"tools": []}})
    await task


@pytest.mark.asyncio
async def test_unknown_tool_is_refused_before_the_wire():
    client, sent = make_client()
    client.tools = {"self.screen.set_theme": {}}
    with pytest.raises(McpError, match="does not offer"):
        await client.call("self.servo.wave_left")
    assert not sent


@pytest.mark.asyncio
async def test_try_call_survives_a_missing_tool():
    client, _ = make_client()
    client.tools = {"self.screen.set_theme": {}}
    assert await client.try_call("self.servo.wave_left") is False
