"""The router decides what to touch; the persona decides what to say.

Most of what matters here is failure behaviour. The router is a side service on
a free tier with a daily cap, and when it is down TARS must still hold a
conversation -- losing a lamp is acceptable, losing the reply is not.
"""

from __future__ import annotations

import json

import pytest

from tars.homeassistant import build as build_home
from tars.router import NO_ACTION, ToolRouter
from tars.router import build as build_router

HOME_RAW = {
    "base_url": "http://ha.invalid:8123",
    "token": "t",
    "switches": {"desk_lamp": {"entity_id": "switch.lamp", "description": "Desk lamp."}},
    "climate": {"office": {"description": "the office", "temperature": "sensor.t"}},
}


def make_router() -> ToolRouter:
    home = build_home(HOME_RAW)
    return ToolRouter(home=home, base_url="http://llm.invalid/v1", model="m")


def reply(calls):
    return {"choices": [{"message": {"tool_calls": calls}}]}


def test_the_schema_offers_no_action_alongside_the_house():
    names = {t["function"]["name"] for t in make_router()._tools}
    assert NO_ACTION in names
    assert "set_switch" in names
    assert "read_sensor" in names


def test_no_action_yields_no_calls():
    # Abstention is the common case -- most sentences are not commands -- so it
    # is a decision, not a failure, and must not reach Home Assistant.
    router = make_router()
    calls = router._parse(
        reply([{"id": "1", "function": {"name": NO_ACTION, "arguments": "{}"}}])
    )
    assert calls == []


def test_a_real_call_is_parsed_with_its_arguments():
    router = make_router()
    calls = router._parse(
        reply(
            [
                {
                    "id": "abc",
                    "function": {
                        "name": "set_switch",
                        "arguments": json.dumps({"device": "desk_lamp", "state": "on"}),
                    },
                }
            ]
        )
    )
    assert len(calls) == 1
    assert calls[0].name == "set_switch"
    assert calls[0].arguments == {"device": "desk_lamp", "state": "on"}


def test_unparsable_arguments_are_dropped_not_guessed():
    # Half a command is worse than none when it is wired to a relay.
    router = make_router()
    calls = router._parse(
        reply([{"id": "1", "function": {"name": "set_switch", "arguments": '{"dev'}}])
    )
    assert calls == []


def test_an_empty_payload_is_survivable():
    assert make_router()._parse({}) == []
    assert make_router()._parse({"choices": []}) == []


async def test_an_unreachable_router_returns_nothing_and_does_not_raise():
    """The conversation outlives the router. A raise here would trade a working
    reply for a failed one over a side service."""
    router = ToolRouter(
        home=build_home(HOME_RAW),
        base_url="http://127.0.0.1:1/v1",  # nothing listens here
        model="m",
        timeout=0.5,
    )
    assert await router.route("Zapal lampke.") == []
    await router.aclose()


def test_no_router_without_a_house():
    # Routing with nothing to route is a misconfiguration, not a feature.
    assert build_router({"base_url": "x", "model": "m"}, None) is None


def test_a_disabled_block_builds_nothing():
    home = build_home(HOME_RAW)
    assert build_router({"enabled": False, "base_url": "x", "model": "m"}, home) is None
    assert build_router(None, home) is None


def test_an_incomplete_block_fails_loudly_at_startup():
    home = build_home(HOME_RAW)
    with pytest.raises(ValueError, match="base_url and model"):
        build_router({"base_url": "x"}, home)


# --------------------------------------------------------- resolving pronouns


def test_the_referent_reaches_the_model_when_there_is_one():
    """Observed in real use: "you can turn it off" right after switching the
    ceiling light on produced a 400 -- tool_choice required, and nothing in the
    request said what "it" was, so the model could not choose and the light
    stayed on."""
    router = make_router()
    sent = {}

    class FakeResponse:
        status = 200

        async def json(self):
            return reply([])

        async def __aenter__(self):
            return self

        async def __aexit__(self, *a):
            return False

    class FakeSession:
        def post(self, url, json=None):
            sent.update(json)
            return FakeResponse()

    async def http():
        return FakeSession()

    router._http = http

    import asyncio

    asyncio.run(router.route("Turn it off.", "ceiling_light"))
    systems = [m["content"] for m in sent["messages"] if m["role"] == "system"]
    assert any("ceiling_light" in c for c in systems)

    sent.clear()
    asyncio.run(router.route("Turn it off."))
    systems = [m["content"] for m in sent["messages"] if m["role"] == "system"]
    assert not any("last device touched" in c for c in systems)


def test_the_previous_sentence_is_context_not_a_command():
    from tars.router import _context

    text = _context(None, "Set the backlight to green.")
    assert "Set the backlight to green." in text
    assert "never act on it again" in text
    assert "last device" not in text
    assert "ceiling_light" in _context("ceiling_light", None)


def test_the_previous_sentence_outranks_the_last_device():
    """Measured: with the last device first, "okay then, turn it on" after a
    sentence about the backlight switched the ceiling light instead."""
    from tars.router import _context

    text = _context("ceiling_light", "Set the backlight to green.")
    assert text.index("backlight to green") < text.index("ceiling_light")


def test_reasoning_effort_defaults_low_and_can_be_unset():
    home = build_home(HOME_RAW)
    assert build_router({"base_url": "x", "model": "m"}, home)._reasoning_effort == "low"
    unset = build_router({"base_url": "x", "model": "m", "reasoning_effort": None}, home)
    assert unset._reasoning_effort is None
