"""Home Assistant control, restricted to an explicit allowlist.

The house has 1339 entities. TARS is given a few dozen of them, and the
restriction is structural rather than advisory: the tool schema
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
import json
import logging
from dataclasses import dataclass, field
from typing import Any, Iterable

import aiohttp

log = logging.getLogger(__name__)

# Only the fields the settings panel's picker shows, rendered by Home Assistant.
_STATES_TEMPLATE = """\
{%- set ns = namespace(out=[]) -%}
{%- for s in states if s.domain in DOMAINS -%}
{%- set ns.out = ns.out + [{"entity_id": s.entity_id, "state": s.state | string,
  "attributes": {"friendly_name": s.attributes.friendly_name | default(none),
  "unit_of_measurement": s.attributes.unit_of_measurement | default(none),
  "supported_color_modes": s.attributes.supported_color_modes | default([]) | list}}] -%}
{%- endfor -%}
{{ ns.out | tojson }}"""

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

_VACUUM_ACTIONS = {
    "start": "vacuum.start",
    "pause": "vacuum.pause",
    "return_home": "vacuum.return_to_base",
}
_MEDIA_ACTIONS = ("volume_up", "volume_down", "set_volume", "mute", "unmute")
# One "louder" is a step a person would make with a remote, not a jump.
_VOLUME_STEP = 0.1

# Named colours rather than numbers. The router picks a word from an enum and
# the gateway owns the RGB, so "zielony" can only ever become one green -- and
# a model has no way to send a value the strip was never meant to show.
COLORS: dict[str, tuple[int, int, int]] = {
    "white": (255, 255, 255),
    "warm_white": (255, 180, 110),
    "red": (255, 0, 0),
    "orange": (255, 110, 0),
    "yellow": (255, 210, 0),
    "green": (0, 255, 0),
    "cyan": (0, 255, 255),
    "blue": (0, 0, 255),
    "purple": (140, 0, 255),
    "pink": (255, 60, 150),
}

TOOL_NAMES = frozenset(
    {
        "set_switch",
        "set_light",
        "set_cover",
        "set_media",
        "set_vacuum",
        "press_button",
        "get_device_state",
        "read_sensor",
    }
)

# Tools that only read. A write that succeeded needs no second trip to the
# model -- TARS already said what he was doing while it ran -- but an answer
# built on a reading cannot be spoken before the reading exists.
READ_TOOLS = frozenset({"get_device_state", "read_sensor"})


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
    # Lights only. Declared in the config rather than read from Home Assistant
    # at startup: the schema has to exist before the house has answered, and
    # an allowlist should say what TARS may do, not what a bulb happens to
    # support today.
    brightness: bool = False
    color: bool = False
    # Vacuums only: the battery lives on a separate sensor entity.
    battery: str | None = None
    # Media players only: the loudest TARS will ever set. A misheard "volume
    # a hundred" should not be able to wake the neighbours.
    max_volume: float = 1.0

    @property
    def domain(self) -> str:
        return self.entity_ids[0].split(".", 1)[0]

    def prompt_line(self) -> str:
        """How this device is described to the model, in both languages.

        The aliases carry the Polish. The model needs them less than you would
        think -- it maps "czas na film" onto a purely English schema unprompted
        -- but "Stol" as the name of a lamp and "Roleta Duza" as the name of a
        blind are proper nouns, and those it cannot infer.

        A key that says it all -- radio_rmf_fm -- may go without a
        description; the router pays for every word on every call.
        """
        line = f"{self.key}: {self.description}" if self.description else self.key
        if self.aliases:
            line += f" (also called: {', '.join(self.aliases)})"
        return line

    def abilities(self) -> str:
        """What can be done beyond on/off, said in words for the persona."""
        extra = []
        if self.brightness:
            extra.append("brightness")
        if self.color:
            extra.append("colour")
        return f" [on/off, {', '.join(extra)}]" if extra else ""


@dataclass(frozen=True)
class Reading:
    """One read-only entity: a PC that is running or not, a power meter, the
    weather. Nothing here has a service TARS could call."""

    key: str
    entity_id: str
    description: str
    aliases: tuple[str, ...] = ()

    @property
    def domain(self) -> str:
        return self.entity_id.split(".", 1)[0]

    def prompt_line(self) -> str:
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
        line = f"{self.key}: temperature and humidity, {self.description}"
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
    media: dict[str, Device] = field(default_factory=dict)
    vacuums: dict[str, Device] = field(default_factory=dict)
    buttons: dict[str, Device] = field(default_factory=dict)
    sensors: dict[str, Reading] = field(default_factory=dict)
    timeout: float = 4.0

    @property
    def lights(self) -> dict[str, Device]:
        """Switches that can do more than on/off."""
        return {
            k: d for k, d in self.switches.items() if d.brightness or d.color
        }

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

    async def _request(
        self, method: str, path: str, body: Any = None, *, text: bool = False
    ) -> Any:
        session = await self._http()
        try:
            async with session.request(
                method, self.base_url + path, json=body
            ) as response:
                if response.status >= 400:
                    detail = " ".join((await response.text()).split())[:200]
                    raise HomeAssistantError(f"{response.status}: {detail}")
                return await (response.text() if text else response.json())
        except asyncio.TimeoutError as exc:
            raise HomeAssistantError("timed out") from exc
        except aiohttp.ClientError as exc:
            raise HomeAssistantError(str(exc)) from exc

    async def _call_service(
        self, service: str, entity_id: str, data: dict[str, Any] | None = None
    ) -> None:
        domain, name = service.split(".", 1)
        await self._request(
            "POST",
            f"/api/services/{domain}/{name}",
            {"entity_id": entity_id, **(data or {})},
        )

    async def list_states(self, domains: Iterable[str]) -> list[dict[str, Any]]:
        """Every state in these domains, for the settings panel's picker.

        /api/states is one JSON document, so one entity whose attributes Home
        Assistant cannot serialise turns the whole answer into a 500 (seen on a
        real house). The template API then renders just the fields needed.
        """
        wanted = sorted(set(domains))
        try:
            states = await self._request("GET", "/api/states")
        except HomeAssistantError as exc:
            log.warning("GET /api/states failed (%s); reading states through a template", exc)
            template = _STATES_TEMPLATE.replace("DOMAINS", json.dumps(wanted))
            rendered = await self._request("POST", "/api/template", {"template": template}, text=True)
            states = json.loads(rendered)
        return [
            s for s in states or []
            if str(s.get("entity_id", "")).split(".", 1)[0] in wanted
        ]

    async def _forecast(self, entity_id: str) -> list[dict[str, Any]]:
        """Daily forecast. Weather entities stopped carrying it as an attribute;
        it is a service with a response now."""
        result = await self._request(
            "POST",
            "/api/services/weather/get_forecasts?return_response",
            {"entity_id": entity_id, "type": "daily"},
        )
        response = (result or {}).get("service_response") or {}
        return list((response.get(entity_id) or {}).get("forecast") or [])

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

    def mentioned(self, text: str) -> str | None:
        """The one device this sentence names, by key or alias, if exactly one.

        For the referent only, never for acting. "Set my PC backlight to
        green" once touched nothing -- no tool for colour existed -- so the
        last device stayed the ceiling light, and "okay, turn it on" switched
        the ceiling light even with the sentence in front of the router.
        Measured twice; the model trusts "last device" over a quoted sentence.
        A plain string match does not.
        """
        folded = f" {_fold(text)} "
        hits: dict[str, int] = {}
        for table in (self.switches, self.covers, self.media, self.vacuums):
            for device in table.values():
                for name in (device.key.replace("_", " "), *device.aliases):
                    phrase = _fold(name)
                    if phrase and f" {phrase} " in folded:
                        hits[device.key] = max(hits.get(device.key, 0), len(phrase))
        if not hits:
            return None
        # "lampa w salonie" and "lampa" can both match; the longest phrase is
        # the most specific claim. Two devices tied on length is ambiguous.
        best = max(hits.values())
        winners = [key for key, length in hits.items() if length == best]
        return winners[0] if len(winners) == 1 else None

    def describe(self) -> str:
        """The allowlist in prose, for the persona rather than the router.

        The router gets the JSON schema; the persona gets this. It needs to
        know what it is able to do -- without it TARS says "I have no access to
        that lamp" while the router is switching the lamp on -- but it does not
        need argument types, and the schema costs ~870 tokens every turn.
        """
        # Aliases are left to the router, which is the one that has to map
        # "listwy" onto led_bars. The persona only needs to know what exists
        # and what it can do, and every token here is paid on every turn of
        # the talking model's capped daily budget.
        def line(d: Device | Reading, extra: str = "") -> str:
            return f"- {d.key}: {d.description}{extra}"

        lines = [line(d, d.abilities()) for d in self.switches.values()]
        lines += [line(d, " [open/close]") for d in self.covers.values()]
        lines += [line(d, " [volume, mute]") for d in self.media.values()]
        lines += [line(d, " [start, pause, send home]") for d in self.vacuums.values()]
        if self.buttons:
            lines.append(
                "- remote buttons: "
                + "; ".join(
                    (b.description or b.key.replace("_", " ")).rstrip(".")
                    for b in self.buttons.values()
                )
            )
        if self.lights:
            lines.append(
                f"- colours: {', '.join(c.replace('_', ' ') for c in COLORS)}"
            )
        if self.sensors:
            lines.append(
                "- readings: " + "; ".join(r.description for r in self.sensors.values())
            )
        if self.climate:
            places = ", ".join(s.description for s in self.climate.values())
            lines.append(f"- temperature and humidity: {places}")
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

        lights = self.lights
        if lights:
            # Already described, with aliases, under set_switch. Repeating that
            # here would cost the router a few hundred tokens a call.
            listing = "\n".join(d.key + d.abilities() for d in lights.values())
            tools.append(
                {
                    "type": "function",
                    "function": {
                        "name": "set_light",
                        "description": (
                            "Change the brightness or colour of a light; this "
                            "also turns it on. For plain on or off use "
                            "set_switch. Only lights marked 'colour' take a "
                            f"colour.\nLights:\n{listing}"
                        ),
                        "parameters": {
                            "type": "object",
                            "properties": {
                                "device": {"type": "string", "enum": sorted(lights)},
                                "brightness": {
                                    "type": "integer",
                                    "minimum": 1,
                                    "maximum": 100,
                                    # Seen: "set it to green" also sent 100,
                                    # silently undoing a dimmed backlight.
                                    "description": (
                                        "Percent. Omit unless the user asked "
                                        "about brightness."
                                    ),
                                },
                                "color": {"type": "string", "enum": list(COLORS)},
                            },
                            "required": ["device"],
                        },
                    },
                }
            )

        if self.media:
            listing = "\n".join(d.prompt_line() for d in self.media.values())
            tools.append(
                {
                    "type": "function",
                    "function": {
                        "name": "set_media",
                        "description": (
                            "Change the volume of a speaker or amplifier, or "
                            "mute it.\n"
                            f"Players:\n{listing}"
                        ),
                        "parameters": {
                            "type": "object",
                            "properties": {
                                "device": {
                                    "type": "string",
                                    "enum": sorted(self.media),
                                },
                                "action": {
                                    "type": "string",
                                    "enum": list(_MEDIA_ACTIONS),
                                },
                                "volume": {
                                    "type": "integer",
                                    "minimum": 0,
                                    "maximum": 100,
                                    "description": "Percent, for set_volume.",
                                },
                            },
                            "required": ["device", "action"],
                        },
                    },
                }
            )

        if self.vacuums:
            listing = "\n".join(d.prompt_line() for d in self.vacuums.values())
            tools.append(
                {
                    "type": "function",
                    "function": {
                        "name": "set_vacuum",
                        "description": (
                            "Start the robot vacuum cleaning, pause it, or "
                            f"send it back to its dock.\nVacuums:\n{listing}"
                        ),
                        "parameters": {
                            "type": "object",
                            "properties": {
                                "device": {
                                    "type": "string",
                                    "enum": sorted(self.vacuums),
                                },
                                "action": {
                                    "type": "string",
                                    "enum": list(_VACUUM_ACTIONS),
                                },
                            },
                            "required": ["device", "action"],
                        },
                    },
                }
            )

        if self.buttons:
            listing = "\n".join(d.prompt_line() for d in self.buttons.values())
            tools.append(
                {
                    "type": "function",
                    "function": {
                        "name": "press_button",
                        "description": (
                            "Press one remote-control button, such as a radio "
                            f"station preset.\nButtons:\n{listing}"
                        ),
                        "parameters": {
                            "type": "object",
                            "properties": {
                                "button": {
                                    "type": "string",
                                    "enum": sorted(self.buttons),
                                }
                            },
                            "required": ["button"],
                        },
                    },
                }
            )

        stateful = (
            set(self.switches) | set(self.covers) | set(self.media) | set(self.vacuums)
        )
        if stateful:
            tools.append(
                {
                    "type": "function",
                    "function": {
                        "name": "get_device_state",
                        "description": (
                            "Check whether a device is currently on, off, open "
                            "or closed, its brightness, colour or volume. Use "
                            "this before answering a question about the state "
                            "of the house; never guess."
                        ),
                        "parameters": {
                            "type": "object",
                            "properties": {
                                "device": {
                                    "type": "string",
                                    "enum": sorted(stateful),
                                }
                            },
                            "required": ["device"],
                        },
                    },
                }
            )

        # Thermometers ride on read_sensor rather than a tool of their own:
        # a separate get_climate cost ~140 router tokens on every call.
        readable = {**self.sensors, **self.climate}
        if readable:
            listing = "\n".join(r.prompt_line() for r in readable.values())
            tools.append(
                {
                    "type": "function",
                    "function": {
                        "name": "read_sensor",
                        "description": (
                            "Read one value from the house: whether a computer "
                            "is running, how much power something draws, the "
                            "temperature and humidity of a room or outside, the "
                            f"weather and its forecast.\nReadings:\n{listing}"
                        ),
                        "parameters": {
                            "type": "object",
                            "properties": {
                                "sensor": {
                                    "type": "string",
                                    "enum": sorted(readable),
                                }
                            },
                            "required": ["sensor"],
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
            if name == "set_light":
                return await self._set_light(
                    str(arguments.get("device", "")),
                    arguments.get("brightness"),
                    arguments.get("color"),
                )
            if name == "set_media":
                return await self._set_media(
                    str(arguments.get("device", "")),
                    str(arguments.get("action", "")),
                    arguments.get("volume"),
                )
            if name == "set_vacuum":
                return await self._set_vacuum(
                    str(arguments.get("device", "")), str(arguments.get("action", ""))
                )
            if name == "press_button":
                return await self._press(str(arguments.get("button", "")))
            if name == "get_device_state":
                return await self._device_state(str(arguments.get("device", "")))
            if name == "read_sensor":
                sensor = str(arguments.get("sensor", ""))
                if sensor in self.climate:
                    return await self._climate(sensor)
                return await self._read(sensor)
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

    async def _set_light(self, key: str, brightness: Any, color: Any) -> str:
        device = self._resolve(self.lights, key)
        if device.domain != "light":
            raise NotAllowed(f"cannot dim a {device.domain}")
        data: dict[str, Any] = {}
        said = []
        if color is not None:
            if not device.color:
                raise NotAllowed(f"{key} has no colour, only brightness")
            rgb = COLORS.get(str(color))
            if rgb is None:
                raise NotAllowed(f"{color!r} is not a colour TARS knows")
            data["rgb_color"] = list(rgb)
            said.append(str(color).replace("_", " "))
        if brightness is not None:
            if not device.brightness:
                raise NotAllowed(f"{key} cannot be dimmed")
            try:
                percent = int(brightness)
            except (TypeError, ValueError):
                raise NotAllowed(f"{brightness!r} is not a percentage") from None
            if not 1 <= percent <= 100:
                raise NotAllowed(f"{percent}% is not between 1 and 100")
            data["brightness_pct"] = percent
            said.append(f"{percent}%")
        if not data:
            raise NotAllowed("neither a brightness nor a colour was given")
        for entity_id in device.entity_ids:
            await self._call_service("light.turn_on", entity_id, data)
        log.info("home: %s -> %s (%s)", key, data, ", ".join(device.entity_ids))
        return f"OK: {key} is now on, {', '.join(said)}"

    async def _set_media(self, key: str, action: str, volume: Any) -> str:
        device = self._resolve(self.media, key)
        if device.domain != "media_player":
            raise NotAllowed(f"{key} is not a media player")
        if action not in _MEDIA_ACTIONS:
            raise NotAllowed(f"{action!r} is not something a speaker does")
        entity_id = device.entity_ids[0]
        if action in ("mute", "unmute"):
            await self._call_service(
                "media_player.volume_mute",
                entity_id,
                {"is_volume_muted": action == "mute"},
            )
            log.info("home: %s -> %s (%s)", key, action, entity_id)
            return f"OK: {key} is {action}d"

        if action == "set_volume":
            try:
                level = int(volume) / 100
            except (TypeError, ValueError):
                raise NotAllowed("set_volume needs a volume in percent") from None
        else:
            # Relative steps are computed here rather than with the player's own
            # volume_up, whose step size is whatever the firmware decided.
            state = await self._state_of(entity_id)
            current = (state.get("attributes") or {}).get("volume_level")
            if current is None:
                raise HomeAssistantError(f"{key} reports no volume; is it off?")
            step = _VOLUME_STEP if action == "volume_up" else -_VOLUME_STEP
            level = float(current) + step
        capped = level > device.max_volume
        level = round(max(0.0, min(level, device.max_volume)), 2)
        await self._call_service(
            "media_player.volume_set", entity_id, {"volume_level": level}
        )
        log.info("home: %s -> volume %.2f (%s)", key, level, entity_id)
        note = " (that is the most TARS is allowed to set)" if capped else ""
        return f"OK: {key} volume is now {round(level * 100)}%{note}"

    async def _set_vacuum(self, key: str, action: str) -> str:
        device = self._resolve(self.vacuums, key)
        service = _VACUUM_ACTIONS.get(action)
        if service is None:
            raise NotAllowed(f"{action!r} is not start, pause or return_home")
        if device.domain != "vacuum":
            raise NotAllowed(f"{key} is not a vacuum")
        for entity_id in device.entity_ids:
            await self._call_service(service, entity_id)
        log.info("home: %s -> %s (%s)", key, action, ", ".join(device.entity_ids))
        return f"OK: {key} was told to {action.replace('_', ' ')}"

    async def _press(self, key: str) -> str:
        device = self._resolve(self.buttons, key)
        if device.domain not in ("button", "input_button"):
            raise NotAllowed(f"{key} is not a button")
        for entity_id in device.entity_ids:
            await self._call_service(f"{device.domain}.press", entity_id)
        log.info("home: pressed %s (%s)", key, ", ".join(device.entity_ids))
        # Infrared has no return path. Home Assistant reports the press, not
        # whether anything across the room saw it.
        return f"OK: pressed {key}; infrared gives no confirmation it was received"

    async def _device_state(self, key: str) -> str:
        table = next(
            (
                t
                for t in (self.switches, self.covers, self.media, self.vacuums)
                if key in t
            ),
            self.switches,
        )
        device = self._resolve(table, key)
        parts = []
        for entity_id in device.entity_ids:
            state = await self._state_of(entity_id)
            parts.append(_describe_state(state))
        # Several entities behind one name can disagree -- one blind open, one
        # shut. Say both rather than picking a winner.
        summary = parts[0] if len(set(parts)) == 1 else ", ".join(parts)
        if device.battery:
            battery = await self._state_of(device.battery)
            summary += f", battery {battery.get('state', 'unknown')}%"
        return f"OK: {key} is {summary}"

    async def _read(self, key: str) -> str:
        reading = self.sensors.get(key)
        if reading is None:
            raise NotAllowed(f"{key} is not something TARS can read")
        state = await self._state_of(reading.entity_id)
        value = state.get("state")
        if value in (None, "unknown", "unavailable"):
            return f"OK: {reading.description} -- unavailable right now"
        attributes = state.get("attributes") or {}

        if reading.domain == "weather":
            weather = await self._weather(reading.entity_id, str(value), attributes)
            return f"OK: {reading.description} -- {weather}"
        if reading.domain == "binary_sensor":
            # "on" means nothing out of context; the device class says what.
            words = _BINARY_WORDS.get(attributes.get("device_class"), ("on", "off"))
            word = words[0] if value == "on" else words[1]
            return f"OK: {reading.description} -- {word}"
        unit = attributes.get("unit_of_measurement", "")
        return f"OK: {reading.description} -- {_round(value)} {unit}".rstrip()

    async def _weather(
        self, entity_id: str, condition: str, attributes: dict[str, Any]
    ) -> str:
        unit = attributes.get("temperature_unit", "")
        now = (
            f"now {_CONDITIONS.get(condition, condition)}, "
            f"{_round(attributes.get('temperature'))}{unit}, "
            f"wind {_round(attributes.get('wind_speed'))} "
            f"{attributes.get('wind_speed_unit', '')}"
        ).rstrip()
        try:
            days = await self._forecast(entity_id)
        except HomeAssistantError as exc:
            # The current reading is still worth saying without the forecast.
            log.warning("forecast for %s failed: %s", entity_id, exc)
            return now
        out = [now]
        for label, day in zip(("today", "tomorrow"), days):
            sky = day.get("condition")
            out.append(
                f"{label} {_CONDITIONS.get(sky, sky)}, "
                f"{_round(day.get('templow'))} to {_round(day.get('temperature'))}{unit}, "
                f"rain chance {_round(day.get('precipitation_probability'))}%"
            )
        return "; ".join(out)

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


# Home Assistant's condition slugs, in words a voice can say.
_CONDITIONS = {
    "clear-night": "clear",
    "partlycloudy": "partly cloudy",
    "lightning-rainy": "thunderstorms with rain",
    "snowy-rainy": "sleet",
    "windy-variant": "windy and cloudy",
    "exceptional": "unusual",
}

# "on" means nothing out of context; the binary sensor's class says what.
_BINARY_WORDS = {
    "running": ("running", "not running"),
    "power": ("powered", "not powered"),
    "door": ("open", "closed"),
    "window": ("open", "closed"),
    "motion": ("motion detected", "no motion"),
    "occupancy": ("occupied", "empty"),
}


_PL_FOLD = str.maketrans("ąćęłńóśźż", "acelnoszz")


def _fold(text: str) -> str:
    """Lowercase, Polish letters to ASCII, punctuation to spaces.

    The aliases in the config are written without diacritics; Whisper writes
    them with. Both have to land on the same string.
    """
    folded = text.lower().translate(_PL_FOLD)
    return " ".join("".join(c if c.isalnum() else " " for c in folded).split())


def _round(value: Any) -> str:
    """Say a sensor value at the precision a person would."""
    try:
        number = float(value)
    except (TypeError, ValueError):
        return str(value)
    if abs(number) >= 100:
        return f"{number:.0f}"
    return f"{number:.1f}".rstrip("0").rstrip(".")


def _describe_state(state: dict[str, Any]) -> str:
    """One entity's state as a phrase, with what matters for its domain."""
    value = str(state.get("state", "unknown"))
    attributes = state.get("attributes") or {}
    position = attributes.get("current_position")
    if position is not None:
        value = f"{value} at {position}%"
    on = value == "on"
    if on and attributes.get("brightness") is not None:
        value += f", brightness {round(attributes['brightness'] / 2.55)}%"
    rgb = attributes.get("rgb_color")
    if on and rgb and attributes.get("color_mode") == "rgb":
        value += f", colour {_nearest_color(rgb)}"
    volume = attributes.get("volume_level")
    if volume is not None:
        value += f", volume {round(float(volume) * 100)}%"
        if attributes.get("is_volume_muted"):
            value += " (muted)"
        if attributes.get("source"):
            value += f", source {attributes['source']}"
    status = attributes.get("status")
    if status and str(status).lower() != str(state.get("state")).lower():
        value += f" ({str(status).lower()})"
    return value


def _nearest_color(rgb: Any) -> str:
    """The named colour closest to what the strip reports.

    Strips round and rescale what they were sent; handing "254, 3, 0" to a
    voice model invites it to read the numbers out.
    """
    try:
        r, g, b = (float(c) for c in rgb)
    except (TypeError, ValueError):
        return "unknown"
    best = min(
        COLORS,
        key=lambda name: sum((a - c) ** 2 for a, c in zip((r, g, b), COLORS[name])),
    )
    return best.replace("_", " ")


def _device(key: str, raw: dict[str, Any]) -> Device:
    entity_ids = raw.get("entity_ids") or raw.get("entity_id")
    if isinstance(entity_ids, str):
        entity_ids = [entity_ids]
    if not entity_ids:
        raise ValueError(f"home_assistant device {key!r} has no entity_id")
    return Device(
        key=key,
        entity_ids=tuple(entity_ids),
        description=str(raw.get("description", "")),
        aliases=tuple(raw.get("aliases") or ()),
        brightness=bool(raw.get("brightness", False)),
        color=bool(raw.get("color", False)),
        battery=raw.get("battery"),
        max_volume=float(raw.get("max_volume", 1.0)),
    )


def build(raw: dict[str, Any] | None) -> HomeAssistant | None:
    """Construct from the ``home_assistant`` config block, or None if absent."""
    if not raw or not raw.get("enabled", True):
        return None
    if not raw.get("base_url") or not raw.get("token"):
        raise ValueError("home_assistant needs base_url and token")

    def table(name: str) -> dict[str, Device]:
        return {k: _device(k, v) for k, v in (raw.get(name) or {}).items()}

    switches, covers = table("switches"), table("covers")
    media, vacuums, buttons = table("media"), table("vacuums"), table("buttons")
    sensors = {
        k: Reading(
            key=k,
            entity_id=str(v["entity_id"]),
            description=str(v.get("description", k)),
            aliases=tuple(v.get("aliases") or ()),
        )
        for k, v in (raw.get("sensors") or {}).items()
    }

    # get_device_state takes one enum across several tables, so a key in two
    # would silently resolve to whichever dict happened to be checked first.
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

    # get_device_state and read_sensor each take one enum across several
    # tables, so a key in two would silently resolve to whichever dict
    # happened to be checked first.
    seen: set[str] = set()
    overlap: set[str] = set()
    for keys in (switches, covers, media, vacuums, buttons, sensors, climate):
        overlap |= seen & set(keys)
        seen |= set(keys)
    if overlap:
        raise ValueError(
            f"home_assistant key used twice: {', '.join(sorted(overlap))}"
        )

    return HomeAssistant(
        base_url=str(raw["base_url"]),
        token=str(raw["token"]),
        switches=switches,
        covers=covers,
        climate=climate,
        media=media,
        vacuums=vacuums,
        buttons=buttons,
        sensors=sensors,
        timeout=float(raw.get("timeout", 4.0)),
    )
