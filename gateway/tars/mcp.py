"""MCP client for talking to the device.

The board is an MCP *server*: it advertises tools (`self.audio_speaker.set_volume`,
`self.screen.set_theme`, and later the servos) and the gateway calls them. The
payloads are ordinary JSON-RPC 2.0 wrapped in the transport's `type: "mcp"`
envelope -- see `docs/reference/xiaozhi-mcp-protocol.md`.

This is the channel Stage 4 uses for motion, so it is worth having solid now
rather than bolted on later.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable
from typing import Any

log = logging.getLogger(__name__)

PROTOCOL_VERSION = "2024-11-05"
_DEFAULT_TIMEOUT = 8.0


class McpError(Exception):
    """The device refused a call, or never answered it."""


class McpClient:
    def __init__(
        self,
        send: Callable[[dict[str, Any]], Awaitable[None]],
        *,
        label: str = "device",
        timeout: float = _DEFAULT_TIMEOUT,
    ) -> None:
        self._send = send
        self._label = label
        self._timeout = timeout
        self._next_id = 1
        self._pending: dict[int, asyncio.Future[Any]] = {}
        self.tools: dict[str, dict[str, Any]] = {}

    # ----------------------------------------------------------------- inbound

    def handle(self, payload: dict[str, Any]) -> None:
        """Resolve a reply. Unknown ids are logged and dropped, not raised."""
        request_id = payload.get("id")
        if request_id is None:
            log.debug("[%s] mcp notification: %s", self._label, payload.get("method"))
            return

        future = self._pending.pop(request_id, None)
        if future is None or future.done():
            log.debug("[%s] mcp reply for unknown id %s", self._label, request_id)
            return

        if "error" in payload:
            future.set_exception(McpError(str(payload["error"])))
        else:
            future.set_result(payload.get("result"))

    # ---------------------------------------------------------------- outbound

    async def request(self, method: str, params: dict[str, Any] | None = None) -> Any:
        request_id = self._next_id
        self._next_id += 1

        future: asyncio.Future[Any] = asyncio.get_running_loop().create_future()
        self._pending[request_id] = future

        payload: dict[str, Any] = {
            "jsonrpc": "2.0",
            "method": method,
            "id": request_id,
        }
        if params is not None:
            payload["params"] = params

        await self._send(payload)
        try:
            return await asyncio.wait_for(future, self._timeout)
        except asyncio.TimeoutError as exc:
            self._pending.pop(request_id, None)
            raise McpError(f"{method} timed out after {self._timeout}s") from exc

    async def initialize(self) -> dict[str, Any]:
        result = await self.request(
            "initialize",
            {
                "protocolVersion": PROTOCOL_VERSION,
                "capabilities": {},
                "clientInfo": {"name": "tars-gateway", "version": "0.1.0"},
            },
        )
        return result or {}

    async def list_tools(
        self, with_user_tools: bool = True
    ) -> dict[str, dict[str, Any]]:
        """Fetch the device's tools, following pagination to the end.

        Tools the firmware marks `[user]` -- reboot, screen snapshot, firmware
        upgrade -- are hidden unless `withUserTools` is set. We want the
        snapshot for iterating on the display, so ask for them.
        """
        self.tools = {}
        cursor: str | None = None
        while True:
            params: dict[str, Any] = {}
            if cursor:
                params["cursor"] = cursor
            if with_user_tools:
                params["withUserTools"] = True
            params = params or None
            result = await self.request("tools/list", params) or {}
            for tool in result.get("tools") or []:
                name = tool.get("name")
                if name:
                    self.tools[name] = tool
            cursor = result.get("nextCursor")
            if not cursor:
                break
        return self.tools

    async def call(self, name: str, arguments: dict[str, Any] | None = None) -> Any:
        if self.tools and name not in self.tools:
            raise McpError(f"device does not offer {name}")
        result = await self.request(
            "tools/call", {"name": name, "arguments": arguments or {}}
        )
        if isinstance(result, dict) and result.get("isError"):
            raise McpError(f"{name} failed: {result.get('content')}")
        return result

    async def try_call(self, name: str, arguments: dict[str, Any] | None = None) -> bool:
        """Call a tool, but treat its absence or failure as a warning.

        Used for cosmetic setup -- a device that will not change its own
        backlight is not a reason to abandon the conversation.
        """
        try:
            await self.call(name, arguments)
            return True
        except McpError as exc:
            log.warning("[%s] %s: %s", self._label, name, exc)
            return False
