"""Home Assistant control, restricted to an explicit allowlist.

The house has 1339 entities. TARS is given nine of them plus four climate
spots, and the restriction is structural rather than advisory: the tool schema
handed to the model is *generated from* the allowlist, so an entity that is not
listed has no name the model could utter. There is no ``entity_id`` anywhere in
the prompt -- the model says "desk_lamp", never
"switch.tasmota_a1b2c3_switch_relay_4".

Three layers, in the order they fail:

1. The model only ever sees logical keys, as a JSON-schema ``enum``.
2. The provider rejects an argument outside that enum.
3. :meth:`dispatch` looks the key up in a dict and refuses anything else.

Layer 3 is the one that matters: the first two are the provider's promises, and
a promise is not a permission check. The 3D printer, the workshop power strips
and the dishwasher are unreachable by construction, not by good manners.
"""

from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass, field
from typing import Any

import aiohttp

log = logging.getLogger(__name__)

# Services we are willing to call, by entity domain. A cover cannot be "turned
# on" and a switch cannot be "opened"; keeping the map explicit means a bad
# pairing fails here, with a clear log line, rather than at Home Assistant.
_SWITCH_SERVICES = {
    "switch": ("switch.turn_on", "switch.turn_off"),
    "light": ("light.turn_on", "light.turn_off"),
    "input_boolean": ("input_boolean.turn_on", "input_boolean.turn_off"),
}
_COVER_ACTIONS = {
    "open": "cover.open_cover",
    "close": "cover.close_cover",
    "stop": "cover.stop_cover",
}

TOOL_NAMES = frozenset(
    {"set_switch", "set_cover", "get_device_state", "get_climate"}
)

# Tools that only read. A write that succeeded needs no second trip to the
# model -- TARS already said what he was doing while it ran -- but an answer
# built on a reading cannot be spoken before the reading exists.
READ_TOOLS = frozenset({"get_device_state", "get_climate"})


class HomeAssistantError(Exception):
    """The house did not answer, or answered badly. Never fatal to a turn."""


class NotAllowed(HomeAssistantError):
    """The model asked for something outside the allowlist.

    Kept distinct from an unreachable house because the two produce different
    sentences. "The lamp is not answering" sends the user to check a relay;
    "that is not something I control" tells them the truth. Collapsing them
    would have TARS blame the network for his own boundary.
    """


@dataclass(frozen=True)
class Device:
    """One switchable or movable thing TARS may touch.

    ``entity_ids`` is a tuple because a logical device can fan out to several
    real ones -- "blinds" means both roller blinds, and saying that twice in
    the config would be worse than saying it once here.
    """

    key: str
    entity_ids: tuple[str, ...]
    description: str
    aliases: tuple[str, ...] = ()

    @property
    def domain(self) -> str:
        return self.entity_ids[0].split(".", 1)[0]

    def prompt_line(self) -> str:
        """How this device is described to the model, in both languages.

        The aliases carry the Polish. The model needs them less than you would
        think -- it maps "czas na film" onto a purely English schema unprompted
        -- but "Stol" as the name of a lamp and "Roleta Duza" as the name of a
        blind are proper nouns, and those it cannot infer.
        """
        line = f"{self.key}: {self.description}"
        if self.aliases:
            line += f" (also called: {', '.join(self.aliases)})"
        return line


@dataclass(frozen=True)
class ClimateSpot:
    """A place with a thermometer, and usually a hygrometer beside it."""

    key: str
    description: str
    temperature: str | None = None
    humidity: str | None = None
    aliases: tuple[str, ...] = ()

    def prompt_line(self) -> str:
        line = f"{self.key}: {self.description}"
        if self.aliases:
            line += f" (also called: {', '.join(self.aliases)})"
        return line


@dataclass
class HomeAssistant:
    base_url: str
    token: str
    switches: dict[str, Device] = field(default_factory=dict)
    covers: dict[str, Device] = field(default_factory=dict)
    climate: dict[str, ClimateSpot] = field(default_factory=dict)
    timeout: float = 4.0

    def __post_init__(self) -> None:
        self.base_url = self.base_url.rstrip("/")
        self._session: aiohttp.ClientSession | None = None

    # ----------------------------------------------------------------- plumbing

    async def _http(self) -> aiohttp.ClientSession:
        if self._session is None or self._session.closed:
            self._session = aiohttp.ClientSession(
                headers={
                    "Authorization": f"Bearer {self.token}",
                    "Content-Type": "application/json",
                },
                timeout=aiohttp.ClientTimeout(total=self.timeout),
            )
        return self._session

    async def _request(self, method: str, path: str, body: Any = None) -> Any:
        session = await self._http()
        try:
            async with session.request(
                method, self.base_url + path, json=body
            ) as response:
                if response.status >= 400:
                    detail = (await response.text())[:200]
                    raise HomeAssistantError(f"{response.status}: {detail}")
                return await response.json()
        except asyncio.TimeoutError as exc:
            raise HomeAssistantError("timed out") from exc
        except aiohttp.ClientError as exc:
            raise HomeAssistantError(str(exc)) from exc

    async def _call_service(self, service: str, entity_id: str) -> None:
        domain, name = service.split(".", 1)
        await self._request(
            "POST", f"/api/services/{domain}/{name}", {"entity_id": entity_id}
        )

    async def _state_of(self, entity_id: str) -> dict[str, Any]:
        result = await self._request("GET", f"/api/states/{entity_id}")
        if not isinstance(result, dict):
            raise HomeAssistantError(f"{entity_id}: unexpected state payload")
        return result

    async def aclose(self) -> None:
        if self._session and not self._session.closed:
            await self._session.close()

    async def ping(self) -> str:
        """Prove the token and the route at startup, not at the first command.

        A dead integration should announce itself in the service log, not by
        TARS confidently saying "done" to a command that went nowhere.
        """
        result = await self._request("GET", "/api/")
        return str((result or {}).get("message", "?"))

    def describe(self) -> str:
        """The allowlist in prose, for the persona rather than the router.

        The router gets the JSON schema; the persona gets this. It needs to
        know what it is able to do -- without it TARS says "I have no access to
        that lamp" while the router is switching the lamp on -- but it does not
        need argument types, and the schema costs ~870 tokens every turn.
        """
        lines = [f"- {d.prompt_line()}" for d in self.switches.values()]
        lines += [f"- {d.prompt_line()}" for d in self.covers.values()]
        if self.climate:
            places = ", ".join(s.prompt_line() for s in self.climate.values())
            lines.append(
                f"- temperature and humidity readings for: {places}"
            )
        return "\n".join(lines)

    # ------------------------------------------------------------------- schema

    def tool_schemas(self) -> list[dict[str, Any]]:
        """The tools the model is offered, built from the allowlist.

        Switches and covers get separate tools on purpose. With one combined
        tool the model can emit "turn on the blinds", which is not a thing;
        with two, that sentence has nowhere to go in the schema.
        """
        tools: list[dict[str, Any]] = []

        if self.switches:
            listing = "\n".join(d.prompt_line() for d in self.switches.values())
            tools.append(
                {
                    "type": "function",
                    "function": {
                        "name": "set_switch",
                        "description": (
                            "Turn a light, lamp or house mode on or off.\n"
                            f"Devices:\n{listing}"
                        ),
                        "parameters": {
                            "type": "object",
                            "properties": {
                                "device": {
                                    "type": "string",
                                    "enum": sorted(self.switches),
                                },
                                "state": {"type": "string", "enum": ["on", "off"]},
                            },
                            "required": ["device", "state"],
                        },
                    },
                }
            )

        if self.covers:
            listing = "\n".join(d.prompt_line() for d in self.covers.values())
            tools.append(
                {
                    "type": "function",
                    "function": {
                        "name": "set_cover",
                        "description": (
                            "Open, close or stop a roller blind.\n"
                            f"Blinds:\n{listing}"
                        ),
                        "parameters": {
                            "type": "object",
                            "properties": {
                                "device": {
                                    "type": "string",
                                    "enum": sorted(self.covers),
                                },
                                "action": {
                                    "type": "string",
                                    "enum": sorted(_COVER_ACTIONS),
                                },
                            },
                            "required": ["device", "action"],
                        },
                    },
                }
            )

        if self.switches or self.covers:
            tools.append(
                {
                    "type": "function",
                    "function": {
                        "name": "get_device_state",
                        "description": (
                            "Check whether a device is currently on, off, open "
                            "or closed. Use this before answering a question "
                            "about the state of the house; never guess."
                        ),
                        "parameters": {
                            "type": "object",
                            "properties": {
                                "device": {
                                    "type": "string",
                                    "enum": sorted(
                                        set(self.switches) | set(self.covers)
                                    ),
                                }
                            },
                            "required": ["device"],
                        },
                    },
                }
            )

        if self.climate:
            listing = "\n".join(s.prompt_line() for s in self.climate.values())
            tools.append(
                {
                    "type": "function",
                    "function": {
                        "name": "get_climate",
                        "description": (
                            "Read the current temperature and humidity in or "
                            f"around the house.\nPlaces:\n{listing}"
                        ),
                        "parameters": {
                            "type": "object",
                            "properties": {
                                "place": {
                                    "type": "string",
                                    "enum": sorted(self.climate),
                                }
                            },
                            "required": ["place"],
                        },
                    },
                }
            )

        return tools

    # ----------------------------------------------------------------- dispatch

    async def dispatch(self, name: str, arguments: dict[str, Any]) -> str:
        """Run one tool call and describe the result in one line for the model.

        Never raises. A failure here is a sentence TARS can say -- "the blind
        did not answer" -- and the turn continues. Raising would cost the user
        a whole reply over one unreachable lamp.
        """
        try:
            if name == "set_switch":
                return await self._set_switch(
                    str(arguments.get("device", "")), str(arguments.get("state", ""))
                )
            if name == "set_cover":
                return await self._set_cover(
                    str(arguments.get("device", "")), str(arguments.get("action", ""))
                )
            if name == "get_device_state":
                return await self._device_state(str(arguments.get("device", "")))
            if name == "get_climate":
                return await self._climate(str(arguments.get("place", "")))
        except NotAllowed as exc:
            log.warning("refused %s%r: %s", name, arguments, exc)
            return f"REFUSED: {exc}"
        except HomeAssistantError as exc:
            log.warning("home call %s%r failed: %s", name, arguments, exc)
            return f"FAILED: the house did not respond ({exc})"
        except Exception:
            log.exception("home call %s%r blew up", name, arguments)
            return "FAILED: internal error talking to the house"
        return f"FAILED: unknown tool {name!r}"

    def _resolve(self, table: dict[str, Device], key: str) -> Device:
        device = table.get(key)
        if device is None:
            # Layer 3. The enum should have stopped this; if it did not, the
            # model invented a device and must not get the benefit of a fuzzy
            # match -- "printer" is not "desk_lamp".
            raise NotAllowed(f"{key} is not something TARS controls")
        return device

    async def _set_switch(self, key: str, state: str) -> str:
        device = self._resolve(self.switches, key)
        if state not in ("on", "off"):
            raise NotAllowed(f"{state!r} is not on or off")
        services = _SWITCH_SERVICES.get(device.domain)
        if services is None:
            raise NotAllowed(f"cannot switch a {device.domain}")
        service = services[0] if state == "on" else services[1]
        for entity_id in device.entity_ids:
            await self._call_service(service, entity_id)
        log.info("home: %s -> %s (%s)", key, state, ", ".join(device.entity_ids))
        return f"OK: {key} is now {state}"

    async def _set_cover(self, key: str, action: str) -> str:
        device = self._resolve(self.covers, key)
        service = _COVER_ACTIONS.get(action)
        if service is None:
            raise NotAllowed(f"{action!r} is not open, close or stop")
        if device.domain != "cover":
            raise NotAllowed(f"cannot move a {device.domain}")
        for entity_id in device.entity_ids:
            await self._call_service(service, entity_id)
        log.info("home: %s -> %s (%s)", key, action, ", ".join(device.entity_ids))
        # Blinds take seconds to travel. Reporting the command rather than the
        # position keeps TARS honest: he knows what he asked for, not what the
        # motor has finished doing.
        return f"OK: {key} is {action}ing now; blinds take a few seconds"

    async def _device_state(self, key: str) -> str:
        table = self.switches if key in self.switches else self.covers
        device = self._resolve(table, key)
        parts = []
        for entity_id in device.entity_ids:
            state = await self._state_of(entity_id)
            value = str(state.get("state", "unknown"))
            position = (state.get("attributes") or {}).get("current_position")
            if position is not None:
                value = f"{value} at {position}%"
            parts.append(value)
        # Several entities behind one name can disagree -- one blind open, one
        # shut. Say both rather than picking a winner.
        summary = parts[0] if len(set(parts)) == 1 else ", ".join(parts)
        return f"OK: {key} is {summary}"

    async def _climate(self, key: str) -> str:
        spot = self.climate.get(key)
        if spot is None:
            raise NotAllowed(f"{key} is not a place TARS can measure")
        readings = []
        for label, entity_id in (
            ("temperature", spot.temperature),
            ("humidity", spot.humidity),
        ):
            if not entity_id:
                continue
            state = await self._state_of(entity_id)
            value = state.get("state")
            if value in (None, "unknown", "unavailable"):
                readings.append(f"{label} unavailable")
                continue
            unit = (state.get("attributes") or {}).get("unit_of_measurement", "")
            # Zigbee sensors report absurd precision. 22.630000000000003 is not
            # a temperature anyone says out loud.
            try:
                value = f"{float(value):.1f}"
            except (TypeError, ValueError):
                value = str(value)
            readings.append(f"{label} {value}{unit}")
        if not readings:
            raise HomeAssistantError(f"{key} has no sensors configured")
        return f"OK: {spot.description} -- {', '.join(readings)}"


def _device(key: str, raw: dict[str, Any]) -> Device:
    entity_ids = raw.get("entity_ids") or raw.get("entity_id")
    if isinstance(entity_ids, str):
        entity_ids = [entity_ids]
    if not entity_ids:
        raise ValueError(f"home_assistant device {key!r} has no entity_id")
    return Device(
        key=key,
        entity_ids=tuple(entity_ids),
        description=str(raw.get("description", key)),
        aliases=tuple(raw.get("aliases") or ()),
    )


def build(raw: dict[str, Any] | None) -> HomeAssistant | None:
    """Construct from the ``home_assistant`` config block, or None if absent."""
    if not raw or not raw.get("enabled", True):
        return None
    if not raw.get("base_url") or not raw.get("token"):
        raise ValueError("home_assistant needs base_url and token")

    switches = {k: _device(k, v) for k, v in (raw.get("switches") or {}).items()}
    covers = {k: _device(k, v) for k, v in (raw.get("covers") or {}).items()}
    overlap = set(switches) & set(covers)
    if overlap:
        # get_device_state takes one enum across both tables, so a key in both
        # would silently resolve to whichever dict happened to be checked first.
        raise ValueError(
            f"home_assistant key used twice: {', '.join(sorted(overlap))}"
        )

    climate = {
        k: ClimateSpot(
            key=k,
            description=str(v.get("description", k)),
            temperature=v.get("temperature"),
            humidity=v.get("humidity"),
            aliases=tuple(v.get("aliases") or ()),
        )
        for k, v in (raw.get("climate") or {}).items()
    }

    return HomeAssistant(
        base_url=str(raw["base_url"]),
        token=str(raw["token"]),
        switches=switches,
        covers=covers,
        climate=climate,
        timeout=float(raw.get("timeout", 4.0)),
    )
