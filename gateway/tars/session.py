"""One conversation with one device.

Owns the device state machine, the utterance buffer, and the
ASR -> LLM -> TTS pipeline. One instance per WebSocket connection.
"""

from __future__ import annotations

import asyncio
import json
import logging
import re
import time
import uuid
from typing import Any

from websockets.exceptions import ConnectionClosed

from . import protocol
from .audio import VoiceEffects, iter_frames, rms_dbfs, transcode
from .config import Config
from .homeassistant import READ_TOOLS, HomeAssistant
from .mcp import McpClient, McpError
from .memory import Memory
from .opus import Decoder, Encoder
from .persona import Persona, parse_persona_command, split_emotion
from .router import ToolRouter
from .providers import (
    ASRProvider,
    LLMProvider,
    ProviderUnavailable,
    ToolCall,
    TTSProvider,
)

log = logging.getLogger(__name__)

# Speak a sentence as soon as it is complete rather than waiting for the whole
# reply -- this is most of the difference between feeling live and feeling slow.
_SENTENCE_END = re.compile(r"(?<=[.!?])\s+|\n+")
_MIN_SENTENCE_CHARS = 12

# Fallback end-of-utterance detection, used only if the device never sends
# "listen stop" (continuously streaming boards). Below this level a frame
# counts as silence.
#
# This is a safety net, not the primary mechanism: the board runs ESP-SR's VAD
# and closes the turn itself. Set it long enough to sit through the pause
# between two sentences -- at 720 ms it cut people off mid-question.
# Whisper does not return an empty string for silence -- it invents plausible
# filler. A lone "." or "Thank you." is the model guessing, not the user
# speaking, and in realtime mode we hand it silence constantly.
_SILENCE_DBFS = -45.0
_SILENCE_FRAMES_TO_CLOSE = 25  # ~1.5 s at 60 ms frames

# An utterance must contain this much actual voice before it is worth
# transcribing. Without it, a couple of noisy frames become a turn, and Whisper
# obligingly invents words to fill them.
_MIN_VOICED_FRAMES = 6  # ~360 ms of speech-level audio

# How long the board keeps playing after we send our last frame. We pace the
# downlink in real time, but the device still has a buffer, and reopening the
# microphone into it means TARS transcribes his own voice.
_PLAYBACK_DRAIN_S = 0.8

# Models trained to call tools emit the syntax whether or not any tools were
# offered. With the router deciding, the persona is sent no schema at all, and
# qwen answers "Zapalam.<tool_call><function=set_switch><parameter=device>..."
# -- prose first, then markup the provider has no reason to parse, which sails
# straight into the speech engine. Observed on real hardware: TARS reading XML
# aloud while the router quietly did the actual work.
#
# The markup always trails the sentence, so the first marker ends the speakable
# part of the turn.
_TOOL_MARKUP = re.compile(
    # No backslash escapes on purpose: this pattern has been mangled twice
    # by shell round-trips, once into a literal backspace that silently
    # stopped it matching. [ ] is a space, the lookahead is a word boundary.
    "<[ ]*/?[ ]*[|]?[ ]*"
    "(?:tool_call|tool_use|function|parameter|tool)"
    "(?![a-z0-9_])",
    re.IGNORECASE,
)


def _speakable(text: str) -> tuple[str, bool]:
    """Cut a reply at the first sign of tool syntax.

    Returns the part worth speaking and whether markup was seen. Once it starts
    there is nothing but markup left, so the caller stops consuming the turn.
    """
    match = _TOOL_MARKUP.search(text)
    if not match:
        return text, False
    return text[: match.start()], True


class Session:
    def __init__(
        self,
        websocket: Any,
        *,
        device_id: str,
        config: Config,
        asr: ASRProvider,
        llm: LLMProvider,
        tts: TTSProvider,
        memory: Memory,
        persona: Persona,
        home: HomeAssistant | None = None,
        router: ToolRouter | None = None,
    ) -> None:
        self.websocket = websocket
        self.device_id = device_id
        self._memory_id = config.memory.memory_id(device_id)
        self.session_id = uuid.uuid4().hex
        self.config = config

        self._asr = asr
        self._llm = llm
        self._tts = tts
        self._memory = memory
        self._persona = persona
        self._home = home
        self._router = router

        self._effects = VoiceEffects(**(config.tts.get("effects") or {}))
        self._decoder = Decoder(config.audio.input_sample_rate)
        self._encoder = Encoder(config.audio.output_sample_rate)

        self._hello: protocol.DeviceHello | None = None
        self._listening = False
        # "auto"/"manual" are turn-based: the board opens and closes each
        # utterance. "realtime" (what device-side AEC selects) streams
        # continuously and never sends listen stop, so the server has to
        # segment turns itself and reopen capture after speaking.
        self._mode = "auto"
        self._utterance = bytearray()
        self._reported_seconds = 0
        self._silent_frames = 0
        self._voiced_frames = 0
        self._dropped_frames = 0
        self._speech_ends_at = 0.0
        self._language: str | None = None
        self._reply_task: asyncio.Task[None] | None = None
        self._first_audio_at: float | None = None
        # What the house last did, so "turn it off" has something to mean.
        # Not history -- one device name, replaced each time.
        self._last_device: str | None = None
        # The sentence before this one, for the router only. "Set the backlight
        # to green" that could not be done, then "okay, turn it on" -- the
        # backlight was never *touched*, so _last_device still named the
        # ceiling light and the router could not resolve "it" at all.
        self._last_request: str | None = None
        self._mcp = McpClient(self._send_mcp, label=device_id)
        self._setup_task: asyncio.Task[None] | None = None
        # Set once "that's all" is heard. A turn-based board sends listen start
        # as soon as the goodbye has played, which would otherwise cancel the
        # reply task -- and the hang-up with it.
        self._dismissing = False

    # ---------------------------------------------------------------- lifecycle

    async def run(self) -> None:
        try:
            async for message in self.websocket:
                if isinstance(message, bytes):
                    await self._on_binary(message)
                else:
                    await self._on_text(message)
        except ConnectionClosed as exc:
            # The board drops the socket without a close frame when a session
            # ends. That is ordinary, not a fault -- do not dress it up as one.
            log.info("[%s] audio channel closed (%s)", self.device_id, exc.__class__.__name__)
        finally:
            await self.close()

    async def close(self) -> None:
        if self._setup_task and not self._setup_task.done():
            self._setup_task.cancel()
        self._cancel_reply()
        self._decoder.close()
        self._encoder.close()

    async def _configure_device(self) -> None:
        """Apply our preferences to the board over MCP.

        The board remembers volume and theme across reboots, which means a
        stray long-press on the volume button leaves it muted until someone
        notices. Asserting them on every connection makes that self-healing.
        """
        try:
            await self._mcp.initialize()
            tools = await self._mcp.list_tools()
            log.info("[%s] device offers %d tools", self.device_id, len(tools))
            log.debug("[%s] tools: %s", self.device_id, sorted(tools))
        except McpError as exc:
            log.warning("[%s] mcp handshake failed: %s", self.device_id, exc)
            return

        device = self.config.device
        if device.volume is not None:
            await self._mcp.try_call(
                "self.audio_speaker.set_volume", {"volume": device.volume}
            )
        if device.theme:
            await self._mcp.try_call("self.screen.set_theme", {"theme": device.theme})
        if device.brightness is not None:
            await self._mcp.try_call(
                "self.screen.set_brightness", {"brightness": device.brightness}
            )

    def _cancel_reply(self) -> None:
        if self._reply_task and not self._reply_task.done():
            self._reply_task.cancel()
        self._reply_task = None

    async def _send(self, payload: str) -> None:
        await self.websocket.send(payload)

    async def _send_mcp(self, payload: dict[str, Any]) -> None:
        await self._send(protocol.mcp(self.session_id, payload))

    # ----------------------------------------------------------------- inbound

    async def _on_text(self, raw: str) -> None:
        try:
            message = json.loads(raw)
        except json.JSONDecodeError:
            log.warning("[%s] non-JSON text frame: %r", self.device_id, raw[:120])
            return

        kind = message.get("type")
        if kind == "hello":
            await self._on_hello(message)
        elif kind == "listen":
            await self._on_listen(message)
        elif kind == "abort":
            log.info("[%s] abort: %s", self.device_id, message.get("reason"))
            self._cancel_reply()
        elif kind == "mcp":
            self._mcp.handle(message.get("payload") or {})
        else:
            log.debug("[%s] unhandled message type %r", self.device_id, kind)

    async def _on_hello(self, message: dict[str, Any]) -> None:
        self._hello = protocol.DeviceHello.parse(message)
        log.info(
            "[%s] hello: v%d, %d Hz, %d ms frames, mcp=%s",
            self.device_id,
            self._hello.version,
            self._hello.sample_rate,
            self._hello.frame_duration_ms,
            self._hello.supports_mcp,
        )
        # The device resamples our downlink, so we answer with our own rate
        # rather than echoing theirs.
        await self._send(
            protocol.server_hello(
                self.session_id,
                self.config.audio.output_sample_rate,
                self.config.audio.frame_duration_ms,
            )
        )

        if self._hello.supports_mcp and self._setup_task is None:
            self._setup_task = asyncio.create_task(self._configure_device())

    async def _on_listen(self, message: dict[str, Any]) -> None:
        state = message.get("state")
        if self._dismissing:
            log.debug("[%s] ignoring listen %s while hanging up", self.device_id, state)
            return
        if state == "start":
            self._cancel_reply()
            self._utterance.clear()
            self._reported_seconds = 0
            self._silent_frames = 0
            self._listening = True
            self._mode = str(message.get("mode") or "auto")
            log.info("[%s] listen start (mode=%s)", self.device_id, self._mode)
        elif state == "stop":
            log.info("[%s] listen stop", self.device_id)
            self._listening = False
            await self._finalize_utterance()
        elif state == "detect":
            # Wake word fired. Any text here is the wake phrase itself, not a
            # question, so it starts a turn but is not sent to the LLM.
            self._cancel_reply()
            self._utterance.clear()
            self._reported_seconds = 0
            log.info("[%s] wake word: %r", self.device_id, message.get("text"))

    async def _on_binary(self, packet: bytes) -> None:
        if not self._listening:
            # Expected while we are speaking: in realtime mode the board keeps
            # streaming, and we deliberately ignore it so TARS does not
            # transcribe his own voice. Anywhere else it means the two ends
            # disagree about who is talking.
            self._dropped_frames += 1
            if self._mode != "realtime" and self._dropped_frames % 200 == 1:
                log.warning(
                    "[%s] dropped %d frames received while not listening",
                    self.device_id,
                    self._dropped_frames,
                )
            return
        try:
            pcm = self._decoder.decode(packet)
        except Exception:
            log.exception("[%s] opus decode failed", self.device_id)
            return

        self._utterance.extend(pcm)
        level = rms_dbfs(pcm)
        self._report_long_utterance(level)

        limit = (
            self.config.audio.max_utterance_seconds
            * self.config.audio.input_sample_rate
            * 2
        )
        if len(self._utterance) >= limit:
            log.info("[%s] utterance hit the length cap", self.device_id)
            self._listening = False
            await self._finalize_utterance()
            return

        # At least 0.5 s of audio before silence is allowed to end the turn.
        captured_enough = len(self._utterance) > self.config.audio.input_sample_rate
        if level < _SILENCE_DBFS:
            self._silent_frames += 1
            heard_speech = self._voiced_frames >= _MIN_VOICED_FRAMES
            if (
                self._silent_frames >= _SILENCE_FRAMES_TO_CLOSE
                and captured_enough
                and heard_speech
            ):
                log.debug("[%s] closing utterance on silence", self.device_id)
                self._listening = False
                await self._finalize_utterance()
        else:
            self._silent_frames = 0
            self._voiced_frames += 1

    def _report_long_utterance(self, level: float) -> None:
        """Say so when a turn refuses to end.

        Seen on real hardware: after a reply, half a minute passed with
        nothing transcribed, and the INFO log could not say whether audio was
        arriving at all. If the room never drops below _SILENCE_DBFS, silence
        never closes the turn and it runs to the length cap -- deaf to the user
        meanwhile. Every 10 s of open turn logs the numbers that tell which.
        """
        bytes_per_s = self.config.audio.input_sample_rate * 2
        seconds = len(self._utterance) // bytes_per_s
        if seconds and seconds % 10 == 0 and seconds != self._reported_seconds:
            self._reported_seconds = seconds
            log.info(
                "[%s] turn still open after %ds: %d voiced / %d trailing silent "
                "frames, last frame %.1f dBFS (silence is < %.0f)",
                self.device_id,
                seconds,
                self._voiced_frames,
                self._silent_frames,
                level,
                _SILENCE_DBFS,
            )

    # ---------------------------------------------------------------- pipeline

    async def _finalize_utterance(self) -> None:
        # Starting a reply always closes capture, whoever asked for it. The
        # realtime path reopens it once playback has drained.
        self._listening = False
        pcm = bytes(self._utterance)
        voiced = self._voiced_frames
        self._utterance.clear()
        self._reported_seconds = 0
        self._silent_frames = 0
        self._voiced_frames = 0
        if len(pcm) < self.config.audio.input_sample_rate:  # under 0.5 s
            return
        if voiced < _MIN_VOICED_FRAMES:
            log.debug("[%s] only %d voiced frames, ignoring", self.device_id, voiced)
            return

        self._cancel_reply()
        self._reply_task = asyncio.create_task(self._respond(pcm))

    async def _respond(self, pcm: bytes) -> None:
        started = time.monotonic()
        try:
            transcript = await self._asr.transcribe(
                pcm, self.config.audio.input_sample_rate
            )
        except ProviderUnavailable as exc:
            log.error("[%s] ASR unavailable: %s", self.device_id, exc)
            await self._say_fallback("My ears are offline. Check the ASR service.")
            return

        text = transcript.text
        if not is_speech(text):
            log.info("[%s] discarding non-speech transcript %r", self.device_id, text)
            return

        # The voice follows the language TARS *answers* in, which is not always
        # the one he was asked in. With persona.language pinned, a Polish
        # question gets an English reply -- and picking the voice off the
        # transcript would have that English read aloud by a Polish speaker.
        if self.config.persona.language == "auto":
            self._language = transcript.language
        else:
            self._language = self.config.persona.language

        log.info(
            "[%s] heard in %.2fs [%s]: %s",
            self.device_id,
            time.monotonic() - started,
            transcript.language or "?",
            text,
        )
        await self._send(protocol.stt(self.session_id, text))
        if is_dismissal(text):
            await self._dismiss()
            return
        command = parse_persona_command(text)
        if command is not None:
            await self._switch_persona(command)
            return
        await self._memory.append(self._memory_id, "user", text)

        messages = [{"role": "system", "content": self._persona.system_prompt()}]
        messages += await self._memory.recent(
            self._memory_id, self.config.memory.recent_turns
        )
        # Last, so it outweighs the tone of the remembered replies above it.
        reminder = self._persona.style_reminder()
        if reminder:
            messages.append({"role": "system", "content": reminder})

        await self._send(protocol.tts_start(self.session_id))
        spoken: list[str] = []
        self._first_audio_at = None
        asr_done = time.monotonic()
        first_token_at: float | None = None

        # With a router, the persona is never offered tools: it measured
        # unreliable at using them once a conversation had any history, and the
        # schema costs ~870 tokens on every turn of a capped daily budget.
        # Without one the persona keeps them -- worse, but better than nothing.
        # Both paths converge on the same _act_on.
        if self._router:
            tools = None
        else:
            tools = self._home.tool_schemas() if self._home else None

        # Started before the persona streams, so the decision matures while
        # TARS is already talking: house control costs nothing in first audio.
        routing = (
            asyncio.create_task(
                self._router.route(text, self._last_device, self._last_request)
            )
            if self._router
            else None
        )
        self._last_request = text

        # What was said before any tool ran. Everything after it belongs to the
        # follow-up turn, and the two are stored separately so the history
        # replays in the order it happened.
        said_before_tools = 0

        try:
            calls: list[ToolCall] = []
            voiceless = False
            try:
                calls, first_token_at = await self._stream_reply(
                    messages, tools, spoken
                )
            except ProviderUnavailable as exc:
                # The router is a different service on a different quota. A
                # mute TARS should still switch the lamp he was asked to
                # switch -- the command was understood, only the reply is lost.
                log.error("[%s] LLM unavailable: %s", self.device_id, exc)
                voiceless = True

            if routing is not None:
                calls = await routing
                routing = None

            if calls:
                # Stays 0 on an ordinary turn, so the whole reply is recorded
                # the plain way; only a tool turn splits into two records.
                said_before_tools = len(spoken)
                await self._act_on(
                    calls, messages, spoken, said_before_tools, mute=voiceless
                )
            else:
                # Nothing landed, but the sentence may still have been about a
                # device -- one it could not change, or a question. That is
                # what the next "it" means, more than whatever moved earlier.
                named = self._home.mentioned(text) if self._home else None
                if named:
                    self._last_device = named

            if not calls and self._router and spoken and claims_action(spoken[0]):
                # The persona speaks while the router is still deciding, so it
                # can announce a switch that never happens. Seen on real
                # hardware: "On." for a lamp the router could not identify,
                # and on the next turn TARS insisted he had switched it -- his
                # own claim was all the history said. Saying so out loud fixes
                # the room, and being spoken it lands in the history too.
                log.info(
                    "[%s] reply claimed an action the router did not take: %r",
                    self.device_id,
                    spoken[0],
                )
                correction = _CORRECTION.get(self._language or "", _CORRECTION["en"])
                spoken.append(correction)
                await self._speak(correction)

            if voiceless and not spoken:
                await self._speak(
                    "The house heard you. My voice did not."
                    if calls
                    else "My brain is not reachable right now."
                )
        except asyncio.CancelledError:
            log.info("[%s] reply cancelled", self.device_id)
            raise
        finally:
            if routing is not None and not routing.done():
                # The turn was cancelled or the model died; nothing will read
                # the decision, and an orphan task would act on a turn the user
                # has already interrupted.
                routing.cancel()
            await self._send(protocol.tts_stop(self.session_id))
            # Must run even when the reply was cancelled or the provider died,
            # or a single failure leaves the board deaf until someone reboots it.
            self._resume_listening()

        reply = " ".join(spoken).strip()
        if reply:
            # Anything said before the tools ran is already stored, alongside
            # the calls themselves; only the follow-up is left to record.
            remainder = " ".join(spoken[said_before_tools:]).strip()
            if remainder:
                await self._memory.append(self._memory_id, "assistant", remainder)
            log.info(
                "[%s] first audio %s, done %.2fs: %s",
                self.device_id,
                f"{self._first_audio_at - started:.2f}s" if self._first_audio_at else "n/a",
                time.monotonic() - started,
                reply,
            )
            log.info(
                "[%s]   breakdown: asr %.2fs | llm first token %s | "
                "speech ready %s",
                self.device_id,
                asr_done - started,
                f"{first_token_at - asr_done:.2f}s" if first_token_at else "n/a",
                f"{self._first_audio_at - (first_token_at or asr_done):.2f}s"
                if self._first_audio_at
                else "n/a",
            )

    async def _stream_reply(
        self,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]] | None,
        spoken: list[str],
    ) -> tuple[list[ToolCall], float | None]:
        """One pass through the model: speak the text, collect the tool calls.

        Text is spoken as it streams, exactly as before tools existed, so a
        plain conversational turn pays nothing for this machinery. Tool calls
        only arrive once the stream ends -- they cannot be acted on earlier
        without risking half a command.
        """
        calls: list[ToolCall] = []
        emotion_sent = False
        muted = False
        buffer = ""
        first_token_at: float | None = None

        async for delta in self._llm.complete(messages, tools):
            if isinstance(delta, ToolCall):
                calls.append(delta)
                continue
            if muted:
                continue
            if first_token_at is None:
                first_token_at = time.monotonic()
            buffer += delta
            buffer, markup = _speakable(buffer)
            if markup:
                # Everything after this is syntax, not speech. Drain the rest
                # of the stream so the connection closes cleanly, but say none
                # of it.
                log.debug(
                    "[%s] dropped hallucinated tool markup from the reply",
                    self.device_id,
                )
                muted = True
            if not emotion_sent and "]" in buffer:
                mood, buffer = split_emotion(buffer)
                await self._send(protocol.emotion(self.session_id, mood))
                emotion_sent = True
            if not emotion_sent:
                # Hold everything back until the tag resolves, otherwise the
                # tag itself gets spoken.
                continue

            # Until something has been said, break at the first clause
            # boundary rather than waiting for a full stop. A long opening
            # sentence otherwise holds the whole reply back.
            if not spoken:
                head, buffer = _first_chunk(buffer)
                if head:
                    spoken.append(head)
                    await self._speak(head)
                    continue

            sentences, buffer = _drain_sentences(buffer)
            for sentence in sentences:
                spoken.append(sentence)
                await self._speak(sentence)

        if not emotion_sent:
            mood, buffer = split_emotion(buffer)
            await self._send(protocol.emotion(self.session_id, mood))

        tail = buffer.strip()
        if tail:
            spoken.append(tail)
            await self._speak(tail)
        return calls, first_token_at

    async def _act_on(
        self,
        calls: list[ToolCall],
        messages: list[dict[str, Any]],
        spoken: list[str],
        said_before_tools: int,
        mute: bool = False,
    ) -> None:
        """Run the model's tool calls, and answer again only when needed.

        A write that succeeded does not earn a second round trip: the model
        narrates the action in the same reply that requests it -- "Odpalam
        kino." arrives with the call attached -- so the user has already heard
        the answer by the time the lamp clicks.

        A reading is different. "How warm is the office" cannot be answered
        before the sensor is read, so that one pays for a second pass. So does
        any failure: TARS saying "done" over a command that did not land is the
        single worst outcome here, and worth 0.3 s to avoid.
        """
        results = []
        for call in calls:
            if self._home is None:
                outcome = "FAILED: house control is not configured"
            else:
                outcome = await self._home.dispatch(call.name, call.arguments)
            log.info(
                "[%s] tool %s(%s) -> %s",
                self.device_id,
                call.name,
                json.dumps(call.arguments, ensure_ascii=False),
                outcome,
            )
            # Only a call that actually landed is worth pointing "it" at.
            target = call.arguments.get("device") or call.arguments.get("place")
            if target and outcome.startswith("OK"):
                self._last_device = str(target)
            results.append(
                {"role": "tool", "tool_call_id": call.id, "content": outcome}
            )

        # A refusal needs a second pass as much as a failure does: the model
        # asked for something outside the allowlist and has to be told, or it
        # reports success for a command that was never run.
        # Record the turn the way it actually happened: the call beside the
        # sentence, not the sentence alone. Storing only the words taught the
        # model that speaking is acting, and tool use collapsed to 0/9.
        wire_calls = [
            {
                "id": call.id,
                "type": "function",
                "function": {
                    "name": call.name,
                    "arguments": json.dumps(call.arguments, ensure_ascii=False),
                },
            }
            for call in calls
        ]
        await self._memory.append(
            self._memory_id,
            "assistant",
            " ".join(spoken[:said_before_tools]).strip(),
            tool_calls=wire_calls,
        )
        for call, result in zip(calls, results):
            await self._memory.append(
                self._memory_id, "tool", result["content"], tool_call_id=call.id
            )

        failed = any(
            r["content"].startswith(("FAILED", "REFUSED")) for r in results
        )
        read = any(call.name in READ_TOOLS for call in calls)
        # With the persona unreachable there is nothing to ask a second time;
        # the devices still moved, and the turn is recorded for the next one.
        if mute or not (failed or read or not spoken):
            return

        follow_up = messages + [
            {
                "role": "assistant",
                "content": " ".join(spoken[:said_before_tools]) or None,
                "tool_calls": wire_calls,
            },
            *results,
        ]
        # No tools on the second pass. The model has its answer; offering the
        # tools again invites it to switch the lamp a second time.
        try:
            await self._stream_reply(follow_up, None, spoken)
        except ProviderUnavailable as exc:
            # Seen on 2026-10-03: a reading succeeded, the second pass hit
            # qwen's per-minute cap, and the exception escaped the turn -- the
            # board sat in "speaking" for 25 s and looked deaf.
            log.error("[%s] LLM unavailable after tools: %s", self.device_id, exc)
            await self._speak("The house answered. My voice did not.")

    async def take_snapshot(self, upload_url: str, quality: int = 80) -> None:
        """Ask the board to JPEG its screen and POST it to us."""
        await self._mcp.call(
            "self.screen.snapshot", {"url": upload_url, "quality": quality}
        )

    def _resume_listening(self) -> None:
        """Reopen capture after speaking, in realtime mode.

        Turn-based modes get a fresh `listen start` from the board; realtime
        never closed the stream, so nobody else will turn it back on.

        Deferred until the speaker has actually gone quiet. Reopening at
        `tts stop` -- when the last frame is merely *sent* -- puts the
        microphone back into the tail of TARS's own reply, which comes back as
        "Oh." or "Thank you." and starts another turn.
        """
        if self._mode != "realtime":
            return
        asyncio.create_task(self._resume_after_playback())

    async def _resume_after_playback(self) -> None:
        delay = self._speech_ends_at + _PLAYBACK_DRAIN_S - time.monotonic()
        if delay > 0:
            await asyncio.sleep(delay)
        self._utterance.clear()
        self._reported_seconds = 0
        self._silent_frames = 0
        self._voiced_frames = 0
        self._dropped_frames = 0
        self._listening = True
        log.debug("[%s] realtime: listening again", self.device_id)

    async def _say_fallback(self, text: str) -> None:
        """Speak an operational message without touching the LLM or memory."""
        await self._send(protocol.emotion(self.session_id, "confused"))
        await self._send(protocol.tts_start(self.session_id))
        try:
            await self._speak(text)
        finally:
            await self._send(protocol.tts_stop(self.session_id))

    async def _dismiss(self) -> None:
        """End the conversation on "that's all, TARS".

        The board treats a closed socket as the end of a chat: it goes back to
        idle and listens for the wake word alone, exactly as after a click on
        PWR. Nothing reaches the LLM or memory -- a goodbye is not worth a slice
        of the daily token budget, nor worth remembering.
        """
        log.info("[%s] dismissed; closing the audio channel", self.device_id)
        self._dismissing = True
        await self._send(protocol.tts_start(self.session_id))
        try:
            await self._speak(_DISMISSAL_REPLY)
        finally:
            await self._send(protocol.tts_stop(self.session_id))
        # Closing at once would cut "Standing by." off in the board's buffer.
        delay = self._speech_ends_at + _PLAYBACK_DRAIN_S - time.monotonic()
        if delay > 0:
            await asyncio.sleep(delay)
        await self.websocket.close()

    async def _switch_persona(self, command: dict[str, object]) -> None:
        """Apply a spoken "calm mode" / "humour 30%" and confirm it.

        Same rules as /debug/persona: global to every device, not persisted,
        and a restart returns to config.yaml. Kept out of the LLM and out of
        memory -- the confirmation is fixed, and a switch is not conversation.
        """
        if "style" in command:
            self._persona.set_style(str(command["style"]))
        if "humor" in command:
            self._persona.set_humor(int(command["humor"]))
        log.info(
            "[%s] persona switched by voice: style=%s humor=%d",
            self.device_id, self._persona.style, self._persona.humor,
        )
        polish = self._language == "pl"
        if "style" in command:
            reply = _STYLE_REPLY["pl" if polish else "en"][self._persona.style]
        else:
            reply = (
                f"Poczucie humoru {self._persona.humor} procent."
                if polish
                else f"Humour setting {self._persona.humor} percent."
            )
        await self._send(protocol.emotion(self.session_id, "confident"))
        await self._send(protocol.tts_start(self.session_id))
        try:
            await self._speak(reply)
        finally:
            await self._send(protocol.tts_stop(self.session_id))

    async def audition(
        self, text: str, tts: TTSProvider | None, effects: VoiceEffects | None
    ) -> None:
        """Speak a test line through the board, outside any conversation.

        Voice tuning has to be judged through this speaker -- it is small and
        colours everything -- and a headphone verdict does not survive the
        trip. Nothing here touches the LLM or memory, and the microphone is
        closed for the duration so TARS does not answer his own sample.
        """
        self._cancel_reply()
        self._listening = False
        await self._send(protocol.tts_start(self.session_id))
        try:
            await self._speak(text, tts=tts, effects=effects)
        finally:
            await self._send(protocol.tts_stop(self.session_id))
            self._resume_listening()

    async def _speak(
        self,
        sentence: str,
        *,
        tts: TTSProvider | None = None,
        effects: VoiceEffects | None = None,
    ) -> None:
        sentence = sentence.strip()
        if not sentence:
            return
        await self._send(protocol.tts_sentence(self.session_id, sentence))
        try:
            encoded = await (tts or self._tts).synthesize(sentence, self._language)
        except ProviderUnavailable as exc:
            log.error("[%s] TTS unavailable: %s", self.device_id, exc)
            return
        if not encoded:
            return

        pcm = await transcode(
            encoded,
            sample_rate=self.config.audio.output_sample_rate,
            filter_chain=(effects or self._effects).filter_chain(
                self.config.audio.output_sample_rate
            ),
        )
        await self._stream_pcm(pcm)

    async def _stream_pcm(self, pcm: bytes) -> None:
        """Send Opus frames at wall-clock pace.

        The device plays from a small buffer: sending flat out overruns it,
        sending on a naive per-frame sleep drifts late. We prime a short burst
        and then pace against a monotonic deadline.
        """
        frame_ms = self.config.audio.frame_duration_ms
        frame_bytes = self.config.audio.output_frame_samples * 2
        prime = 3
        deadline = time.monotonic()

        # Playback continues past the last send by roughly the device's buffer.
        self._speech_ends_at = max(self._speech_ends_at, time.monotonic()) + len(
            pcm
        ) / (self.config.audio.output_sample_rate * 2)

        for index, frame in enumerate(iter_frames(pcm, frame_bytes)):
            packet = self._encoder.encode(frame)
            await self.websocket.send(packet)
            if self._first_audio_at is None:
                self._first_audio_at = time.monotonic()
            if index < prime:
                deadline = time.monotonic()
                continue
            deadline += frame_ms / 1000.0
            delay = deadline - time.monotonic()
            if delay > 0:
                await asyncio.sleep(delay)
            else:
                # We fell behind (slow TTS or network); reset rather than
                # accumulate an ever-growing debt.
                deadline = time.monotonic()


_CLAUSE_END = re.compile(r"(?<=[,;:.!?])\s")
_MIN_FIRST_CHUNK = 20


_HALLUCINATIONS = {
    "thank you.", "thanks for watching!", "you", "bye.", "thank you very much.",
    "please subscribe.", "okay.", "mm-hmm.", "uh.", "um.",
}


def _loops(text: str) -> bool:
    """Spot a transcript that has fallen into a repeating phrase.

    Whisper does not return an empty string for silence, and the microphone is
    reopened after every reply, so it gets handed silence constantly. Besides
    the stock phrases it also stutters:

        "I am going to go ahead and get a little bit of a little bit of a
         little bit of a little bit."

    That is not in any phrase list and never will be -- it is generated. The
    shape is what gives it away: a run of words repeated back to back. Real
    speech does that with single words ("no, no, no") but almost never with a
    phrase of two or more, three times over.
    """
    words = [w for w in re.split(r"\W+", text.lower()) if w]
    for size in range(2, 7):
        for start in range(len(words) - size * 3 + 1):
            phrase = words[start : start + size]
            if all(
                words[start + n * size : start + (n + 1) * size] == phrase
                for n in (1, 2)
            ):
                return True
    return False


def is_speech(text: str) -> bool:
    """Decide whether a transcript is worth answering.

    Whisper fills silence with punctuation and stock phrases from its training
    data. Requiring at least one letter or digit kills the punctuation case;
    the phrase list covers the handful it reaches for most often, and the loop
    check covers the ones it invents.
    """
    cleaned = text.strip()
    if not cleaned:
        return False
    if not any(char.isalnum() for char in cleaned):
        return False
    if cleaned.lower() in _HALLUCINATIONS:
        return False
    return not _loops(cleaned)


# The whole utterance has to be the dismissal. "That's all I wanted to ask" is
# a sentence, not a goodbye, and ending the chat on it would cut someone off.
# Whisper spells the name every way it can hear it; Polish is accepted because
# questions still arrive in Polish even though answers are pinned to English.
#
# Said twice is still a goodbye: "To wszystko. To wszystko." reached the
# gateway on real hardware and was answered as a question.
#
# "That's all cars." also reached the gateway, on 2026-10-03.
_DISMISSAL_ONCE = (
    r"(?:(?:that'?s|that is) all(?: for (?:now|today))?|to wszystko)"
    r"(?: (?:tars|tarz|tarts|stars|cars|tarsy))?"
)
_DISMISSAL = re.compile(rf"{_DISMISSAL_ONCE}(?: {_DISMISSAL_ONCE})?")
_DISMISSAL_REPLY = "Standing by."
_STYLE_REPLY = {
    "en": {"calm": "Calm mode.", "classic": "Classic mode."},
    "pl": {"calm": "Tryb spokojny.", "classic": "Tryb klasyczny."},
}


# First-person announcements of a change, the way the persona makes them while
# the router is still working: "On.", "Turning it on.", "Zapalam lampke."
# Matched against the opening clause only. That is where the persona puts the
# action, and later sentences are more often about the past ("I turned the
# light off earlier") than claims about this turn.
_CLAIM = re.compile(
    r"^(?:on|off|done|lights? (?:on|off)|gotowe|zrobione)\W*$"
    r"|\b(?:turning|switching|dimming|brightening|opening|closing|starting|"
    r"setting (?:it|the|them)|sending|pressing (?:it|the)|checking|"
    r"wlaczam|wylaczam|zapalam|gasze|odpalam|otwieram|zamykam|ustawiam|"
    r"sciemniam|rozjasniam|sprawdzam)\b",
    re.IGNORECASE,
)
_PL_FOLD = str.maketrans("ąćęłńóśźż", "acelnoszz")

_CORRECTION = {
    "en": "Correction: nothing in the house changed. Which device did you mean?",
    "pl": "Poprawka: nic w domu sie nie zmienilo. Ktore urzadzenie?",
}


def claims_action(sentence: str) -> bool:
    """Does this opening clause announce that something in the house moved?"""
    folded = sentence.strip().lower().translate(_PL_FOLD)
    return _CLAIM.search(folded) is not None


def is_dismissal(text: str) -> bool:
    """Is this "that's all, TARS" -- the spoken way to end a conversation?"""
    cleaned = text.lower().replace("’", "'")
    cleaned = " ".join(re.sub(r"[^\w' ]+", " ", cleaned).split())
    return _DISMISSAL.fullmatch(cleaned) is not None


def _first_chunk(buffer: str) -> tuple[str, str]:
    """Carve an early opening fragment out of a streaming reply.

    Waiting for a full stop is the right rule for every sentence but the first:
    a long opening clause delays the entire reply by seconds. Break at the
    first punctuation once there is enough to be worth speaking.
    """
    if len(buffer) < _MIN_FIRST_CHUNK:
        return "", buffer
    match = None
    for match in _CLAUSE_END.finditer(buffer):
        if match.end() >= _MIN_FIRST_CHUNK:
            break
    else:
        return "", buffer
    if match is None or match.end() < _MIN_FIRST_CHUNK:
        return "", buffer
    return buffer[: match.start() + 1].strip(), buffer[match.end() :]


def _drain_sentences(buffer: str) -> tuple[list[str], str]:
    """Pull complete sentences out of a streaming buffer.

    Very short fragments are merged forward so abbreviations and decimals do
    not get spoken as separate utterances.
    """
    parts = _SENTENCE_END.split(buffer)
    if len(parts) < 2:
        return [], buffer

    remainder = parts[-1]
    complete = [part.strip() for part in parts[:-1] if part.strip()]
    if not complete:
        return [], buffer

    out: list[str] = []
    held: list[str] = []
    for sentence in complete:
        held.append(sentence)
        candidate = " ".join(held)
        if len(candidate) >= _MIN_SENTENCE_CHARS:
            out.append(candidate)
            held = []

    if held:
        remainder = (" ".join(held) + " " + remainder).strip()
    return out, remainder
