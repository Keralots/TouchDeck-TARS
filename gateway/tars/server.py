"""Network surface: the OTA/config HTTP endpoint and the WebSocket server.

The device is pointed at us by the OTA endpoint, not by a compile-time
constant. It POSTs its board info on boot, we hand back the WebSocket URL and
token, and the firmware stores them in NVS (namespace "websocket", keys "url",
"token", "version" -- see main/protocols/websocket_protocol.cc upstream).
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import time
from dataclasses import asdict, replace
from datetime import datetime, timedelta
from http import HTTPStatus
from pathlib import Path
from typing import Any

from aiohttp import web
from websockets.asyncio.server import ServerConnection, serve

from .admin import Admin
from .audio import VoiceEffects
from .config import Config
from .homeassistant import build as build_home
from .memory import Memory
from .router import build as build_router
from .persona import STYLES, Persona
from .providers import TTSProvider, build_asr, build_llm, build_tts
from .providers.tts_piper import PiperTTS
from .session import Session
from .settings import Settings, apply_persona, apply_startup, effective_home

log = logging.getLogger(__name__)

WS_PATH = "/xiaozhi/v1/"
OTA_PATH = "/xiaozhi/ota/"


class Gateway:
    def __init__(self, config: Config) -> None:
        self.config = config
        # What config.yaml said, for "reset" in the settings panel.
        self.configured_persona = replace(config.persona)
        self.configured_home = dict(config.home_assistant)
        self.settings = Settings(config.resolve("data/settings.json"))
        apply_startup(config, self.settings)
        self.persona = Persona(
            name=config.persona.name,
            humor=config.persona.humor,
            honesty=config.persona.honesty,
            language=config.persona.language,
        )
        # Built with the configured dials first, so "classic" can return to
        # them after a live switch, then moved to the configured style.
        self.persona.set_style(config.persona.style)
        saved_persona = self.settings.get("persona")
        if isinstance(saved_persona, dict):
            try:
                apply_persona(self.persona, config, saved_persona)
            except (ValueError, TypeError) as exc:
                log.error("ignoring saved persona settings: %s", exc)
        self.memory = Memory(config.resolve(config.memory.path))
        self.asr = build_asr(config.asr)
        self.llm = build_llm(config.llm)
        self.tts = build_tts(config.tts)
        try:
            self.home = build_home(config.home_assistant)
        except ValueError as exc:
            if self.settings.get("home_assistant") is None:
                raise
            log.error("saved Home Assistant settings are invalid (%s); using config.yaml", exc)
            config.home_assistant = self.configured_home
            self.home = build_home(config.home_assistant)
        # The persona only mentions the house when there is a house to mention.
        self.persona.house_devices = self.home.describe() if self.home else ""
        self.router = build_router(config.router, self.home)
        self._sessions: dict[str, Session] = {}
        self.connected_at: dict[str, float] = {}
        self.admin = Admin(self, os.environ.get("TARS_ADMIN_PASSWORD"))
        self._last_snapshot: Path | None = None
        self._audition_tts: dict[tuple[str, float | None], TTSProvider] = {}

    # --------------------------------------------------------------- websocket

    def _authorize(self, connection: ServerConnection, request: Any) -> Any:
        """Reject bad paths and tokens during the handshake."""
        if request.path.rstrip("/") != WS_PATH.rstrip("/"):
            log.warning("rejecting websocket path %r", request.path)
            return connection.respond(HTTPStatus.NOT_FOUND, "no\n")

        expected = self.config.server.auth_token
        if not expected:
            return None

        presented = request.headers.get("Authorization", "")
        if presented.startswith("Bearer "):
            presented = presented[7:]
        if presented != expected:
            log.warning("rejecting websocket: bad or missing token")
            return connection.respond(HTTPStatus.UNAUTHORIZED, "no\n")
        return None

    async def _handle_connection(self, websocket: ServerConnection) -> None:
        headers = websocket.request.headers if websocket.request else {}
        device_id = headers.get("Device-Id") or headers.get("device-id") or "unknown"
        client_id = headers.get("Client-Id") or headers.get("client-id") or ""

        log.info(
            "device connected: %s (client %s), persona style=%s humor=%d",
            device_id, client_id or "-", self.persona.style, self.persona.humor,
        )
        session = Session(
            websocket,
            device_id=device_id,
            config=self.config,
            asr=self.asr,
            llm=self.llm,
            tts=self.tts,
            memory=self.memory,
            persona=self.persona,
            home=self.home,
            router=self.router,
        )
        self._sessions[device_id] = session
        self.connected_at[device_id] = time.time()
        try:
            await session.run()
        except Exception:
            log.exception("session for %s died", device_id)
        finally:
            if self._sessions.get(device_id) is session:
                self._sessions.pop(device_id, None)
                self.connected_at.pop(device_id, None)
            log.info("device disconnected: %s", device_id)

    # --------------------------------------------------------- settings panel

    @property
    def sessions(self) -> dict[str, Session]:
        return self._sessions

    def set_persona(self, values: dict[str, Any]) -> None:
        apply_persona(self.persona, self.config, values)
        p = self.persona
        self.settings.set(
            "persona",
            {"style": p.style, "humor": p.humor, "honesty": p.honesty, "language": p.language},
        )
        log.info("persona saved: style=%s humor=%d honesty=%d language=%s",
                 p.style, p.humor, p.honesty, p.language)

    def reset_persona(self) -> None:
        self.settings.clear("persona")
        original = self.configured_persona
        apply_persona(self.persona, self.config, {"style": original.style})
        self.persona.language = self.config.persona.language = original.language

    async def set_home(self, block: dict[str, Any]) -> None:
        """Validate, save and switch to a new allowlist; new conversations use it."""
        raw = effective_home(self.configured_home, block)
        home = build_home(raw)
        router = build_router(self.config.router, home)
        self.settings.set("home_assistant", block)
        self._swap_home(raw, home, router)

    async def reset_home(self) -> None:
        home = build_home(self.configured_home)
        router = build_router(self.config.router, home)
        self.settings.clear("home_assistant")
        self._swap_home(self.configured_home, home, router)

    def _swap_home(self, raw: dict[str, Any], home: Any, router: Any) -> None:
        old = (self.home, self.router)
        self.config.home_assistant = raw
        self.home, self.router = home, router
        self.persona.house_devices = home.describe() if home else ""
        # A conversation in progress still holds the old clients; close them later.
        asyncio.get_running_loop().call_later(
            60, lambda: asyncio.ensure_future(self._close_clients(*old))
        )
        if home is not None:
            asyncio.ensure_future(self._check_home())

    @staticmethod
    async def _close_clients(*clients: Any) -> None:
        for client in clients:
            if client is not None:
                await client.aclose()

    # -------------------------------------------------------------------- http

    def _websocket_url(self) -> str:
        return (
            f"ws://{self.config.server.public_host}:"
            f"{self.config.server.websocket_port}{WS_PATH}"
        )

    async def _handle_ota(self, request: web.Request) -> web.Response:
        device_id = request.headers.get("Device-Id", "unknown")
        try:
            body = await request.json()
        except (json.JSONDecodeError, ValueError):
            body = {}

        current = (body.get("application") or {}).get("version", "0.0.0")
        log.info("OTA check from %s (firmware %s)", device_id, current)

        # Echoing the running version back means "you are up to date"; we do not
        # serve firmware images, the device is flashed from a workstation.
        payload: dict[str, Any] = {
            "server_time": {
                "timestamp": int(time.time() * 1000),
                # time.timezone is the standard-time offset and ignores DST,
                # which would leave the clock on the device an hour out for
                # half the year. Ask the current local time instead.
                "timezone_offset": int(
                    (
                        datetime.now().astimezone().utcoffset() or timedelta()
                    ).total_seconds()
                    // 60
                ),
            },
            "firmware": {"version": current, "url": ""},
            "websocket": {
                "url": self._websocket_url(),
                "version": 1,
            },
        }
        if self.config.server.auth_token:
            payload["websocket"]["token"] = self.config.server.auth_token

        return web.json_response(payload)

    # ------------------------------------------------------------- snapshots

    def _snapshot_dir(self) -> Path:
        path = self.config.resolve("data/snapshots")
        path.mkdir(parents=True, exist_ok=True)
        return path

    async def _handle_snapshot_upload(self, request: web.Request) -> web.Response:
        """Receive a JPEG the board pushed after `self.screen.snapshot`."""
        target = self._snapshot_dir() / f"{int(time.time())}.jpg"
        written = 0
        with target.open("wb") as handle:
            reader = await request.multipart()
            while (part := await reader.next()) is not None:
                while chunk := await part.read_chunk():
                    handle.write(chunk)
                    written += len(chunk)

        if not written:
            target.unlink(missing_ok=True)
            return web.json_response({"error": "empty upload"}, status=400)

        self._last_snapshot = target
        log.info("screen snapshot: %s (%d bytes)", target, written)
        return web.json_response({"saved": target.name, "bytes": written})

    async def _handle_snapshot_trigger(self, request: web.Request) -> web.Response:
        """Ask a connected board to photograph its own screen.

        Cheaper than asking a human to point a phone at it, and the only way to
        iterate on the display without being in the room.
        """
        if not self._sessions:
            return web.json_response({"error": "no device connected"}, status=409)

        device_id = request.query.get("device") or next(iter(self._sessions))
        session = self._sessions.get(device_id)
        if session is None:
            return web.json_response({"error": f"no session for {device_id}"}, status=404)

        upload_url = (
            f"http://{self.config.server.public_host}:"
            f"{self.config.server.http_port}/snapshot"
        )
        before = self._last_snapshot
        try:
            await session.take_snapshot(upload_url, int(request.query.get("quality", 80)))
        except Exception as exc:
            return web.json_response({"error": str(exc)}, status=502)

        if self._last_snapshot is None or self._last_snapshot == before:
            return web.json_response({"error": "device reported success but sent nothing"}, status=502)
        return web.json_response({"saved": str(self._last_snapshot)})

    async def _handle_say(self, request: web.Request) -> web.Response:
        """Play a line through the board with trial voice settings.

        Body: {"text": ..., "voice": ..., "length_scale": ..., "effects": {...}}.
        Everything but the text is optional and falls back to what ships, so a
        request can change exactly one variable. Nothing is persisted: the
        config file stays the source of truth until a setting is chosen.
        """
        if not self._sessions:
            return web.json_response({"error": "no device connected"}, status=409)
        device_id = request.query.get("device") or next(iter(self._sessions))
        session = self._sessions.get(device_id)
        if session is None:
            return web.json_response({"error": f"no session for {device_id}"}, status=404)

        try:
            body = await request.json()
            text = str(body["text"])
            effects = VoiceEffects(
                **{**(self.config.tts.get("effects") or {}), **body.get("effects", {})}
            )
        except (ValueError, KeyError, TypeError) as exc:
            return web.json_response({"error": f"bad request: {exc}"}, status=400)

        voice = body.get("voice")
        length_scale = body.get("length_scale")
        tts = None
        if voice is not None or length_scale is not None:
            if self.config.tts.provider != "piper":
                return web.json_response(
                    {"error": "voice overrides need the piper provider"}, status=400
                )
            voice = voice or self.config.tts.get("voice", "en_US-ryan-medium")
            if length_scale is None:
                length_scale = self.config.tts.get("length_scale")
            # Cached so trying ten effect settings loads the voice once.
            key = (voice, length_scale)
            tts = self._audition_tts.get(key)
            if tts is None:
                tts = self._audition_tts[key] = PiperTTS(
                    voice=voice,
                    voice_dir=self.config.tts.get("voice_dir"),
                    length_scale=length_scale,
                )

        started = time.monotonic()
        try:
            await session.audition(text, tts, effects)
        except Exception as exc:
            return web.json_response({"error": str(exc)}, status=502)
        log.info(
            "audition on %s: voice=%s length_scale=%s effects=%s",
            device_id, voice or "(shipping)", length_scale, effects,
        )
        return web.json_response(
            {
                "device": device_id,
                "voice": voice or "(shipping)",
                "length_scale": length_scale,
                "effects": asdict(effects),
                "seconds": round(time.monotonic() - started, 2),
            }
        )

    async def _handle_health(self, _: web.Request) -> web.Response:
        return web.json_response(
            {
                "status": "ok",
                "websocket": self._websocket_url(),
                "devices": sorted(self._sessions),
                "persona": {
                    "name": self.persona.name,
                    "humor": self.persona.humor,
                    "honesty": self.persona.honesty,
                    "style": self.persona.style,
                },
            }
        )

    async def _handle_persona(self, request: web.Request) -> web.Response:
        """Read or switch the persona live, for trying a style on real turns.

        POST body: {"style": ..., "humor": ..., "honesty": ...}, all optional,
        or the same keys as query parameters (?style=calm&humor=30) -- which
        survive Windows PowerShell, whose native-command quoting strips the
        quotes out of a JSON body. Query keys win over body keys.
        A style resets the dials to its starting point; dials given alongside
        it are applied after. Takes effect on the next turn of every device.
        Nothing is persisted: a restart returns to config.yaml.
        """
        if request.method == "POST":
            try:
                body = await request.json() if request.can_read_body else {}
                if not isinstance(body, dict):
                    raise TypeError("body must be a JSON object")
                body = {**body, **request.query}
                if "humor" in body:
                    body["humor"] = int(body["humor"])
                if "honesty" in body:
                    body["honesty"] = int(body["honesty"])
                if "style" in body:
                    self.persona.set_style(str(body["style"]))
                if "humor" in body:
                    self.persona.set_humor(body["humor"])
                if "honesty" in body:
                    self.persona.set_honesty(body["honesty"])
            except (ValueError, TypeError, AttributeError) as exc:
                return web.json_response({"error": f"bad request: {exc}"}, status=400)
            log.info(
                "persona switched: style=%s humor=%d honesty=%d",
                self.persona.style, self.persona.humor, self.persona.honesty,
            )
        return web.json_response(
            {
                "style": self.persona.style,
                "humor": self.persona.humor,
                "honesty": self.persona.honesty,
                "styles": list(STYLES),
                "configured": self.config.persona.style,
            }
        )

    # ------------------------------------------------------------------- serve

    def http_app(self) -> web.Application:
        app = web.Application(middlewares=[self.admin.middleware])
        self.admin.register(app)
        # The firmware POSTs when it has a system-info body and GETs when it
        # does not (ota.cc picks the method from the payload length), and it is
        # inconsistent about the trailing slash. Accept all four.
        for path in (OTA_PATH, OTA_PATH.rstrip("/")):
            app.router.add_post(path, self._handle_ota)
            app.router.add_get(path, self._handle_ota)
        app.router.add_post("/snapshot", self._handle_snapshot_upload)
        app.router.add_post("/debug/snapshot", self._handle_snapshot_trigger)
        app.router.add_post("/debug/say", self._handle_say)
        app.router.add_get("/health", self._handle_health)
        app.router.add_get("/debug/persona", self._handle_persona)
        app.router.add_post("/debug/persona", self._handle_persona)
        return app

    async def serve_forever(self) -> None:
        runner = web.AppRunner(self.http_app())
        await runner.setup()
        site = web.TCPSite(
            runner, self.config.server.host, self.config.server.http_port
        )
        await site.start()
        log.info(
            "OTA endpoint on http://%s:%d%s",
            self.config.server.host,
            self.config.server.http_port,
            OTA_PATH,
        )

        # Local models load in tens of seconds and the first synthesis is
        # slower than the rest. Pay both now, not on the first person to speak.
        for name, provider in (("ASR", self.asr), ("TTS", self.tts)):
            warm_up = getattr(provider, "warm_up", None)
            if callable(warm_up):
                asyncio.create_task(self._warm_up(name, warm_up))

        if self.home is not None:
            asyncio.create_task(self._check_home())

        if not self.config.server.auth_token:
            log.warning(
                "auth_token is not set: any host that can reach port %d can talk "
                "to this gateway. Only run this way on a trusted LAN.",
                self.config.server.websocket_port,
            )

        try:
            async with serve(
                self._handle_connection,
                self.config.server.host,
                self.config.server.websocket_port,
                process_request=self._authorize,
                max_size=2**20,
                ping_interval=20,
                ping_timeout=20,
                # The board never answers a close frame. At the default 10 s,
                # "that's all, TARS" left it believing the chat was still on
                # for ten seconds while the gateway had stopped listening --
                # it looked hung. It notices a dropped connection at once.
                close_timeout=1,
            ):
                log.info("TARS is listening on %s", self._websocket_url())
                await asyncio.Future()
        finally:
            await runner.cleanup()
            await self.aclose()

    async def _check_home(self) -> None:
        """Prove the Home Assistant token at boot, not at the first command.

        A dead integration must announce itself in the service log. The
        alternative is TARS saying "done" to a command that went nowhere,
        which is worse than saying he cannot reach the house.
        """
        assert self.home is not None
        try:
            message = await self.home.ping()
        except Exception as exc:
            log.error(
                "Home Assistant unreachable at %s (%s); house control will "
                "fail until this is fixed",
                self.home.base_url,
                exc,
            )
            return
        if self.router is None:
            log.warning(
                "no router configured: the persona model decides tool use, "
                "which measured 2/9 on this allowlist once a conversation has "
                "any history"
            )
        log.info(
            "Home Assistant at %s: %s -- %d switches (%d dimmable), %d blinds, "
            "%d players, %d vacuums, %d buttons, %d readings, %d climate spots",
            self.home.base_url,
            message,
            len(self.home.switches),
            len(self.home.lights),
            len(self.home.covers),
            len(self.home.media),
            len(self.home.vacuums),
            len(self.home.buttons),
            len(self.home.sensors),
            len(self.home.climate),
        )

    @staticmethod
    async def _warm_up(name: str, warm_up) -> None:
        try:
            await warm_up()
        except Exception:
            # A cold model is a slow first turn, not a reason to refuse to boot.
            log.exception("%s warm-up failed; it will load on first use", name)

    async def aclose(self) -> None:
        await self.asr.aclose()
        await self.llm.aclose()
        await self.tts.aclose()
        if self.home is not None:
            await self.home.aclose()
        if self.router is not None:
            await self.router.aclose()
        self.memory.close()
        self.admin.close()
