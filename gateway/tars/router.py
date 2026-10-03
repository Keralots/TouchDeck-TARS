"""Deciding which device to touch, separately from deciding what to say.

TARS's own model was chosen for character over obedience, and that choice keeps
paying -- in both directions. Measured on this allowlist, the persona model
picks the right tool 5/9 with an empty history and 2/9 with any history at all,
in every storage format tried. Two independent causes were found and fixed
before this module existed, and the ceiling still sat near half.

So the jobs are split. This router sees no persona and no conversation: a bare
instruction, the tool schema, and one sentence. It runs with
``tool_choice="required"`` so that "say something instead of acting" is not an
option the model has, and a ``no_action`` tool gives "required" an honest answer
for a sentence that is not a command.

Measured the same way, 20 calls per model:

    gpt-oss-20b    commands 12/12   abstentions 8/8   mean 0.45s
    gpt-oss-120b   commands 12/12   abstentions 8/8   mean 0.48s
    persona model  ~2/9 with history

The abstention column is the one that matters. A router that fires on "how are
you" is worse than no router, and "turn off the 3D printer" -- an imperative
about a device deliberately left out of the allowlist -- is in that set.

Three further things fall out of the split. The router runs concurrently with
the persona's stream, so first audio is unchanged. The tool schema stops being
sent to the persona, which is 870 tokens a turn against a daily cap we have
already hit once. And per-model daily limits mean a second model adds budget
rather than dividing it.
"""

from __future__ import annotations

import asyncio
import json
import logging
import time
from typing import Any

import aiohttp

from .homeassistant import HomeAssistant
from .providers.base import ToolCall

log = logging.getLogger(__name__)

NO_ACTION = "no_action"

_NO_ACTION_TOOL = {
    "type": "function",
    "function": {
        "name": NO_ACTION,
        "description": (
            "The user said nothing that requires touching the house. Use this "
            "for greetings, chat, questions about yourself, and anything about "
            "a device you do not control."
        ),
        "parameters": {"type": "object", "properties": {}},
    },
}

# One call per sentence is a limit of the model, not of this code. Measured
# 2026-10-03: "turn off the backlight and turn on the LED bars" gets only the
# first call from gpt-oss-20b, with or without parallel_tool_calls and with a
# prompt asking for one call per action. Two commands need two sentences.
_SYSTEM = (
    "You route household voice commands to exactly one tool call. Reply only "
    "with a tool call, never with text. The user speaks Polish or English. If "
    "the sentence is not a request to change or read something in the house, "
    f"call {NO_ACTION}."
)


def _context(referent: str | None, previous: str | None) -> str:
    """The two hints for a pronoun, most recent first.

    Order matters. Measured: with "the last device touched was ceiling_light"
    first, "okay then, turn it on" after a sentence about the backlight still
    switched the ceiling light. The previous sentence is newer than the last
    action, so when it names a device, that is what "it" means.
    """
    lines = ["Only for resolving words like it, that or this."]
    if previous:
        lines.append(
            f'The user\'s previous sentence was "{previous[:200]}". It has '
            "already been handled; never act on it again. If it named a "
            "device, it and that mean that device."
        )
    if referent:
        lines.append(
            f"Otherwise, the last device actually switched was {referent}."
            if previous
            else f"The last device actually switched was {referent}."
        )
    return " ".join(lines)


class ToolRouter:
    def __init__(
        self,
        home: HomeAssistant,
        base_url: str,
        model: str,
        api_key: str | None = None,
        timeout: float = 8.0,
        reasoning_effort: str | None = "low",
    ) -> None:
        self._home = home
        self._url = base_url.rstrip("/") + "/chat/completions"
        self._model = model
        self._api_key = api_key
        self._timeout = aiohttp.ClientTimeout(total=timeout)
        self._reasoning_effort = reasoning_effort
        self._session: aiohttp.ClientSession | None = None
        self._tools = home.tool_schemas() + [_NO_ACTION_TOOL]

    async def _http(self) -> aiohttp.ClientSession:
        if self._session is None or self._session.closed:
            headers = {"Content-Type": "application/json"}
            if self._api_key:
                headers["Authorization"] = f"Bearer {self._api_key}"
            self._session = aiohttp.ClientSession(
                headers=headers, timeout=self._timeout
            )
        return self._session

    async def route(
        self,
        text: str,
        referent: str | None = None,
        previous: str | None = None,
    ) -> list[ToolCall]:
        """Decide what the sentence asks the house to do. Never raises.

        ``referent`` names the device this conversation last acted on. The
        router is given no conversation on purpose -- history is what collapsed
        tool use to 2/9 -- but "you can turn it off" is the most natural way
        anyone follows up a command, and with nothing to resolve "it" against
        the model cannot choose at all. Groq answers a required tool choice it
        cannot make with a 400, so the lamp simply stays on.

        One line naming the last device is not a conversation. It is the
        smallest thing that makes a pronoun mean something.

        ``previous`` is the user's sentence before this one, for the case the
        last device cannot cover: a request that failed or was refused touched
        nothing, so "set the backlight to green" followed by "okay, turn it
        on" left "it" pointing at the ceiling light from two turns earlier.
        It is marked as context, not as a request, so that "thanks" after a
        command does not run the command again.

        A router that cannot be reached must cost the user a device, not a
        reply: TARS still speaks, the lamp simply does not move, and the log
        says why. Raising here would trade a working conversation for a failed
        one over an unreachable side service.
        """
        body = {
            "model": self._model,
            # gpt-oss reasons before it calls, and the reasoning counts against
            # max_tokens. At the default effort and 150 tokens, the wider
            # allowlist of 2026-10-03 made it think itself out of budget and
            # return nothing -- "Zgas lampke" and both pronoun probes failed
            # with an empty generation. At "low" a decision costs 40-75.
            "max_tokens": 300,
            **(
                {"reasoning_effort": self._reasoning_effort}
                if self._reasoning_effort
                else {}
            ),
            # The router is not being creative. Sampling only adds variance to
            # a decision that should be the same every time it is asked.
            "temperature": 0.0,
            "tools": self._tools,
            "tool_choice": "required",
            "messages": [
                {"role": "system", "content": _SYSTEM},
                *(
                    [{"role": "system", "content": _context(referent, previous)}]
                    if referent or previous
                    else []
                ),
                {"role": "user", "content": text},
            ],
        }
        started = time.monotonic()
        try:
            session = await self._http()
            async with session.post(self._url, json=body) as response:
                if response.status != 200:
                    detail = (await response.text())[:200]
                    if "tool_use_failed" in detail:
                        # Required a choice, could not make one. Usually an
                        # unresolved pronoun, occasionally a sentence that only
                        # looks like a command. Either way: touch nothing.
                        log.info(
                            "router could not resolve %r to a device", text[:60]
                        )
                    else:
                        log.warning("router %s: %s", response.status, detail)
                    return []
                payload = await response.json()
        except (aiohttp.ClientError, asyncio.TimeoutError) as exc:
            log.warning("router unreachable: %s", exc)
            return []

        calls = self._parse(payload)
        log.debug(
            "routed %r in %.2fs -> %s",
            text[:60],
            time.monotonic() - started,
            [c.name for c in calls] or "no_action",
        )
        return calls

    def _parse(self, payload: dict[str, Any]) -> list[ToolCall]:
        choices = payload.get("choices") or []
        if not choices:
            return []
        raw = (choices[0].get("message") or {}).get("tool_calls") or []
        calls: list[ToolCall] = []
        for index, item in enumerate(raw):
            function = item.get("function") or {}
            name = function.get("name")
            if not name or name == NO_ACTION:
                # Abstention is the common case: most sentences are not
                # commands. It is a decision, not a failure.
                continue
            try:
                arguments = json.loads(function.get("arguments") or "{}")
            except json.JSONDecodeError:
                log.warning("router produced unparsable arguments for %s", name)
                continue
            if not isinstance(arguments, dict):
                continue
            calls.append(
                ToolCall(
                    id=item.get("id") or f"router_{index}",
                    name=name,
                    arguments=arguments,
                )
            )
        return calls

    async def aclose(self) -> None:
        if self._session and not self._session.closed:
            await self._session.close()


def build(
    raw: dict[str, Any] | None, home: HomeAssistant | None
) -> ToolRouter | None:
    """Construct from the ``router`` config block.

    Without a house there is nothing to route, so a router configured alongside
    a disabled Home Assistant block is simply not built.
    """
    if home is None or not raw or not raw.get("enabled", True):
        return None
    if not raw.get("base_url") or not raw.get("model"):
        raise ValueError("router needs base_url and model")
    return ToolRouter(
        home=home,
        base_url=str(raw["base_url"]),
        model=str(raw["model"]),
        api_key=raw.get("api_key"),
        timeout=float(raw.get("timeout", 8.0)),
        reasoning_effort=raw.get("reasoning_effort", "low"),
    )
