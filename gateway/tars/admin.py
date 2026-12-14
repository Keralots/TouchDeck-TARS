"""The settings panel at /admin/: login, a JSON API, and the static page.

Off unless TARS_ADMIN_PASSWORD is set. With it set, /debug/* needs the same
password, as a session cookie or "Authorization: Bearer <password>".
"""

from __future__ import annotations

import asyncio
import collections
import hmac
import json
import logging
import re
import secrets
import time
from importlib import resources
from typing import TYPE_CHECKING, Any, Awaitable, Callable

from aiohttp import web

from .audio import VoiceEffects, pcm_to_wav, transcode
from .homeassistant import build as build_home
from .persona import STYLES
from .settings import LANGUAGES, PERSONA_KEYS, home_token

if TYPE_CHECKING:
    from .server import Gateway

log = logging.getLogger(__name__)

COOKIE = "tars_admin"
SESSION_SECONDS = 12 * 3600
# Five wrong passwords from one address lock it out for the rest of the window.
LOGIN_WINDOW = 300.0
LOGIN_FAILURES = 5
FAIL_DELAY = 0.5
# Fetch from the page sends it; a form posted from another site cannot.
CSRF_HEADER = "X-TARS-Admin"

STATIC = {
    "": ("index.html", "text/html"),
    "app.js": ("app.js", "application/javascript"),
    "style.css": ("style.css", "text/css"),
}

# Which allowlist table an entity goes to, by domain; only domains the
# gateway can drive or read are offered.
TABLE_FOR_DOMAIN = {
    "switch": "switches",
    "light": "switches",
    "input_boolean": "switches",
    "cover": "covers",
    "media_player": "media",
    "vacuum": "vacuums",
    "button": "buttons",
    "input_button": "buttons",
    "sensor": "sensors",
    "binary_sensor": "sensors",
    "weather": "sensors",
}
TABLES = ("switches", "covers", "media", "vacuums", "buttons", "sensors", "climate")
_COLOR_MODES = {"hs", "rgb", "rgbw", "rgbww", "xy"}
_DIM_MODES = _COLOR_MODES | {"brightness", "color_temp", "white"}

Handler = Callable[[web.Request], Awaitable[web.StreamResponse]]


class LogBuffer(logging.Handler):
    """The last warnings and errors, for the status page."""

    def __init__(self, size: int = 100) -> None:
        super().__init__(level=logging.WARNING)
        self.records: collections.deque[dict[str, Any]] = collections.deque(maxlen=size)

    def emit(self, record: logging.LogRecord) -> None:
        self.records.append(
            {
                "time": record.created,
                "level": record.levelname,
                "logger": record.name,
                "message": record.getMessage(),
            }
        )


def slug(text: str) -> str:
    key = re.sub(r"[^a-z0-9]+", "_", text.lower()).strip("_")
    return key or "device"


def suggest_description(domain: str, name: str, unit: str | None) -> str:
    """A first description; the persona only knows a device by what this says."""
    if domain == "weather":
        return f"the weather now and the forecast ({name})"
    if domain == "binary_sensor":
        return f"whether {name} is on"
    if domain == "sensor":
        return f"{name}, in {unit}" if unit else name
    return name


def light_abilities(attributes: dict[str, Any]) -> tuple[bool, bool]:
    modes = set(attributes.get("supported_color_modes") or ())
    return bool(modes & _DIM_MODES), bool(modes & _COLOR_MODES)


class Admin:
    def __init__(self, gateway: "Gateway", password: str | None) -> None:
        self.gateway = gateway
        self.password = password or None
        self.logs = LogBuffer()
        logging.getLogger().addHandler(self.logs)
        self._sessions: dict[str, float] = {}
        self._failures: dict[str, list[float]] = {}

    @property
    def enabled(self) -> bool:
        return self.password is not None

    def close(self) -> None:
        logging.getLogger().removeHandler(self.logs)

    # ------------------------------------------------------------------ wiring

    def register(self, app: web.Application) -> None:
        if not self.enabled:
            log.info("settings panel off: set TARS_ADMIN_PASSWORD to enable /admin/")
            return
        r = app.router
        r.add_get("/admin", self._redirect)
        for name in STATIC:
            r.add_get(f"/admin/{name}", self._static)
        r.add_post("/admin/api/login", self._login)
        r.add_post("/admin/api/logout", self._logout)
        r.add_get("/admin/api/session", self._session_state)
        r.add_get("/admin/api/status", self._status)
        r.add_get("/admin/api/persona", self._persona_get)
        r.add_put("/admin/api/persona", self._persona_put)
        r.add_delete("/admin/api/persona", self._persona_reset)
        r.add_post("/admin/api/preview", self._preview)
        r.add_get("/admin/api/memory", self._memory_list)
        r.add_get("/admin/api/memory/{device}", self._memory_rows)
        r.add_delete("/admin/api/memory/{device}", self._memory_forget)
        r.add_put("/admin/api/aliases", self._aliases_put)
        r.add_post("/admin/api/devices/{device}/reconnect", self._reconnect)
        r.add_get("/admin/api/home", self._home_get)
        r.add_put("/admin/api/home", self._home_put)
        r.add_delete("/admin/api/home", self._home_reset)
        r.add_post("/admin/api/home/test", self._home_test)
        r.add_post("/admin/api/home/entities", self._home_entities)
        log.info("settings panel on /admin/")

    @web.middleware
    async def middleware(self, request: web.Request, handler: Handler) -> web.StreamResponse:
        path = request.path
        if not self.enabled and path.startswith("/admin"):
            raise web.HTTPNotFound()
        guarded_api = path.startswith("/admin/api/") and path not in (
            "/admin/api/login",
            "/admin/api/session",
        )
        guarded_debug = self.enabled and path.startswith("/debug/")
        if guarded_api or guarded_debug:
            if not self._authorized(request):
                return web.json_response({"error": "login required"}, status=401)
        if path.startswith("/admin/api/") and request.method not in ("GET", "HEAD"):
            if request.headers.get(CSRF_HEADER) != "1" or not self._same_origin(request):
                return web.json_response({"error": "cross-site request refused"}, status=403)
        return await handler(request)

    # --------------------------------------------------------------- sessions

    def _authorized(self, request: web.Request) -> bool:
        if not self.enabled:
            return False
        token = request.cookies.get(COOKIE)
        now = time.time()
        if token and self._sessions.get(token, 0) > now:
            return True
        bearer = request.headers.get("Authorization", "")
        if bearer.startswith("Bearer ") and self._check(bearer[7:]):
            return True
        return False

    def _check(self, password: str) -> bool:
        assert self.password is not None
        return hmac.compare_digest(password.encode(), self.password.encode())

    @staticmethod
    def _same_origin(request: web.Request) -> bool:
        origin = request.headers.get("Origin")
        if not origin:
            return True
        return origin.split("://", 1)[-1] == request.host

    async def _login(self, request: web.Request) -> web.Response:
        peer = request.remote or "?"
        now = time.time()
        recent = [t for t in self._failures.get(peer, []) if now - t < LOGIN_WINDOW]
        self._failures[peer] = recent
        if len(recent) >= LOGIN_FAILURES:
            return web.json_response({"error": "too many attempts, wait a few minutes"}, status=429)
        try:
            password = str((await request.json())["password"])
        except (ValueError, KeyError, TypeError):
            return web.json_response({"error": "bad request"}, status=400)
        if not self._check(password):
            recent.append(now)
            log.warning("settings panel: wrong password from %s", peer)
            await asyncio.sleep(FAIL_DELAY)
            return web.json_response({"error": "wrong password"}, status=401)
        self._failures.pop(peer, None)
        self._sessions = {t: exp for t, exp in self._sessions.items() if exp > now}
        token = secrets.token_urlsafe(32)
        self._sessions[token] = now + SESSION_SECONDS
        response = web.json_response({"ok": True})
        response.set_cookie(
            COOKIE, token, max_age=SESSION_SECONDS, httponly=True, samesite="Strict", path="/"
        )
        return response

    async def _logout(self, request: web.Request) -> web.Response:
        self._sessions.pop(request.cookies.get(COOKIE, ""), None)
        response = web.json_response({"ok": True})
        response.del_cookie(COOKIE, path="/")
        return response

    async def _session_state(self, request: web.Request) -> web.Response:
        return web.json_response({"authenticated": self._authorized(request)})

    async def _redirect(self, _: web.Request) -> web.Response:
        raise web.HTTPFound("/admin/")

    async def _static(self, request: web.Request) -> web.Response:
        filename, content_type = STATIC[request.path[len("/admin/"):]]
        body = resources.files("tars").joinpath("web", filename).read_bytes()
        return web.Response(
            body=body,
            content_type=content_type,
            charset="utf-8",
            headers={"Cache-Control": "no-cache", "X-Frame-Options": "DENY"},
        )

    # ----------------------------------------------------------------- status

    async def _status(self, _: web.Request) -> web.Response:
        g = self.gateway
        cfg = g.config
        return web.json_response(
            {
                "devices": [
                    {"device_id": d, "since": g.connected_at.get(d)}
                    for d in sorted(g.sessions)
                ],
                "providers": {
                    "asr": _provider(cfg.asr),
                    "llm": _provider(cfg.llm),
                    "tts": _provider(cfg.tts),
                    "router": cfg.router.get("model") if g.router else None,
                },
                "home": {
                    "enabled": g.home is not None,
                    "base_url": g.home.base_url if g.home else None,
                },
                "auth_token_set": bool(cfg.server.auth_token),
                "logs": list(self.logs.records)[::-1],
            }
        )

    # ---------------------------------------------------------------- persona

    def _persona_state(self) -> dict[str, Any]:
        p = self.gateway.persona
        return {
            "style": p.style,
            "humor": p.humor,
            "honesty": p.honesty,
            "language": p.language,
            "styles": list(STYLES),
            "languages": list(LANGUAGES),
            "saved": self.gateway.settings.get("persona") is not None,
        }

    async def _persona_get(self, _: web.Request) -> web.Response:
        return web.json_response(self._persona_state())

    async def _persona_put(self, request: web.Request) -> web.Response:
        try:
            body = await request.json()
            values = {k: body[k] for k in PERSONA_KEYS if k in body}
            self.gateway.set_persona(values)
        except (ValueError, TypeError, AttributeError) as exc:
            return web.json_response({"error": str(exc)}, status=400)
        return web.json_response(self._persona_state())

    async def _persona_reset(self, _: web.Request) -> web.Response:
        self.gateway.reset_persona()
        return web.json_response(self._persona_state())

    async def _preview(self, request: web.Request) -> web.Response:
        try:
            body = await request.json()
            text = str(body.get("text") or "").strip()[:300]
        except (ValueError, TypeError, AttributeError):
            return web.json_response({"error": "bad request"}, status=400)
        if not text:
            return web.json_response({"error": "nothing to say"}, status=400)
        g = self.gateway
        rate = g.config.audio.output_sample_rate
        language = body.get("language") or (
            None if g.persona.language == "auto" else g.persona.language
        )
        try:
            encoded = await g.tts.synthesize(text, language)
            effects = VoiceEffects(**(g.config.tts.get("effects") or {}))
            pcm = await transcode(encoded, sample_rate=rate, filter_chain=effects.filter_chain(rate))
        except Exception as exc:  # a failed preview must not take the panel down
            log.warning("preview failed: %s", exc)
            return web.json_response({"error": f"speech failed: {exc}"}, status=502)
        return web.Response(body=pcm_to_wav(pcm, rate), content_type="audio/wav")

    # ----------------------------------------------------------------- memory

    async def _memory_list(self, _: web.Request) -> web.Response:
        g = self.gateway
        known = {d["device_id"]: d for d in await g.memory.devices()}
        for device in g.sessions:
            known.setdefault(device, {"device_id": device, "rows": 0, "last": None})
        for alias in g.config.memory.aliases:
            known.setdefault(alias, {"device_id": alias, "rows": 0, "last": None})
        for entry in known.values():
            entry["connected"] = entry["device_id"] in g.sessions
        return web.json_response(
            {
                "devices": list(known.values()),
                "aliases": g.config.memory.aliases,
                "aliases_saved": g.settings.get("memory_aliases") is not None,
            }
        )

    async def _memory_rows(self, request: web.Request) -> web.Response:
        rows = await self.gateway.memory.transcript(request.match_info["device"], 60)
        return web.json_response({"rows": rows})

    async def _memory_forget(self, request: web.Request) -> web.Response:
        removed = await self.gateway.memory.forget(request.match_info["device"])
        log.info("settings panel: forgot %d rows of %s", removed, request.match_info["device"])
        return web.json_response({"removed": removed})

    async def _aliases_put(self, request: web.Request) -> web.Response:
        try:
            body = await request.json()
            aliases = body["aliases"]
            if not isinstance(aliases, dict):
                raise TypeError("aliases must be an object")
            clean = {str(k).strip(): str(v).strip() for k, v in aliases.items() if str(k).strip()}
            if any(not v or k.lower() == v.lower() for k, v in clean.items()):
                raise ValueError("every alias needs a different device to share with")
        except (ValueError, KeyError, TypeError) as exc:
            return web.json_response({"error": str(exc)}, status=400)
        self.gateway.config.memory.aliases = clean
        self.gateway.settings.set("memory_aliases", clean)
        return web.json_response({"aliases": clean})

    async def _reconnect(self, request: web.Request) -> web.Response:
        session = self.gateway.sessions.get(request.match_info["device"])
        if session is None:
            return web.json_response({"error": "not connected"}, status=404)
        await session.websocket.close()
        return web.json_response({"ok": True})

    # ---------------------------------------------------------- home assistant

    def _home_state(self) -> dict[str, Any]:
        g = self.gateway
        block = {k: v for k, v in g.config.home_assistant.items() if k != "token"}
        estimate = None
        if g.home is not None:
            # Roughly four characters a token; the router sends this every turn.
            estimate = len(json.dumps(g.home.tool_schemas())) // 4
        return {
            "enabled": g.home is not None,
            "config": {
                "enabled": bool(block.get("enabled", bool(block))),
                "base_url": block.get("base_url", ""),
                "timeout": block.get("timeout", 4.0),
                **{t: block.get(t) or {} for t in TABLES},
            },
            "token_set": bool(home_token(g.configured_home)),
            "saved": g.settings.get("home_assistant") is not None,
            "router": g.router is not None,
            "schema_tokens": estimate,
        }

    async def _home_get(self, _: web.Request) -> web.Response:
        return web.json_response(self._home_state())

    async def _home_put(self, request: web.Request) -> web.Response:
        try:
            body = await request.json()
            if not isinstance(body, dict):
                raise TypeError("body must be an object")
            block: dict[str, Any] = {
                "enabled": bool(body.get("enabled", True)),
                "base_url": str(body.get("base_url", "")).strip(),
                "timeout": float(body.get("timeout", 4.0)),
            }
            for table in TABLES:
                entries = body.get(table) or {}
                if not isinstance(entries, dict):
                    raise TypeError(f"{table} must be an object")
                if entries:
                    block[table] = entries
            await self.gateway.set_home(block)
        except (ValueError, KeyError, TypeError) as exc:
            return web.json_response({"error": str(exc)}, status=400)
        return web.json_response(self._home_state())

    async def _home_reset(self, _: web.Request) -> web.Response:
        try:
            await self.gateway.reset_home()
        except ValueError as exc:
            return web.json_response({"error": str(exc)}, status=400)
        return web.json_response(self._home_state())

    async def _home_client(self, request: web.Request):
        body = await request.json() if request.can_read_body else {}
        base_url = str((body or {}).get("base_url") or self.gateway.config.home_assistant.get("base_url") or "")
        token = home_token(self.gateway.configured_home)
        if not base_url or not token:
            raise ValueError("needs a Home Assistant address and HA_TOKEN in the environment")
        return build_home({"base_url": base_url, "token": token, "timeout": 8.0})

    async def _home_test(self, request: web.Request) -> web.Response:
        try:
            home = await self._home_client(request)
        except (ValueError, TypeError) as exc:
            return web.json_response({"error": str(exc)}, status=400)
        try:
            message = await home.ping()
        except Exception as exc:
            return web.json_response({"error": f"no answer: {exc}"}, status=502)
        finally:
            await home.aclose()
        return web.json_response({"message": message})

    async def _home_entities(self, request: web.Request) -> web.Response:
        try:
            home = await self._home_client(request)
        except (ValueError, TypeError) as exc:
            return web.json_response({"error": str(exc)}, status=400)
        try:
            states = await home.list_states(TABLE_FOR_DOMAIN)
        except Exception as exc:
            return web.json_response({"error": f"no answer: {exc}"}, status=502)
        finally:
            await home.aclose()
        entities = []
        for state in states:
            entity_id = str(state.get("entity_id", ""))
            domain = entity_id.split(".", 1)[0]
            table = TABLE_FOR_DOMAIN[domain]
            attributes = state.get("attributes") or {}
            dim, color = light_abilities(attributes) if domain == "light" else (False, False)
            name = str(attributes.get("friendly_name") or entity_id)
            entities.append(
                {
                    "entity_id": entity_id,
                    "name": name,
                    "description": suggest_description(
                        domain, name, attributes.get("unit_of_measurement")
                    ),
                    "table": table,
                    "state": state.get("state"),
                    "unit": attributes.get("unit_of_measurement"),
                    "brightness": dim,
                    "color": color,
                    "key": slug(str(attributes.get("friendly_name") or entity_id.split(".", 1)[1])),
                }
            )
        entities.sort(key=lambda e: (e["table"], e["name"].lower()))
        return web.json_response({"entities": entities})


def _provider(cfg: Any) -> dict[str, Any]:
    return {
        "provider": cfg.provider,
        "model": cfg.get("model") or cfg.get("voice"),
        "key_set": bool(cfg.get("api_key")) if "api_key" in cfg.options else None,
    }
