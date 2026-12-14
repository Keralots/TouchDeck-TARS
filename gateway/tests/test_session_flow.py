"""End-to-end exercise of a turn with every external service stubbed out.

Proves the wiring: hello handshake, utterance buffering, the ASR -> LLM -> TTS
order, emotion extraction, and that audio actually reaches the socket.
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator

import pytest

from tars import session as session_module
from tars.audio import VoiceEffects
from tars.config import (
    AudioConfig,
    Config,
    DeviceConfig,
    MemoryConfig,
    PersonaConfig,
    ProviderConfig,
    ServerConfig,
)
from tars.memory import Memory
from tars.persona import Persona
from tars.providers.base import (
    ASRProvider,
    LLMProvider,
    ToolCall,
    Transcript,
    TTSProvider,
)
from tars.session import Session

FRAME_BYTES = 16000 * 60 // 1000 * 2


class FakeSocket:
    """Minimal stand-in for a websockets connection."""

    def __init__(self) -> None:
        self.sent: list[str | bytes] = []
        self.closed = False

    async def send(self, payload: str | bytes) -> None:
        self.sent.append(payload)

    async def close(self) -> None:
        self.closed = True

    def texts(self) -> list[dict]:
        return [json.loads(p) for p in self.sent if isinstance(p, str)]

    def audio_frames(self) -> list[bytes]:
        return [p for p in self.sent if isinstance(p, bytes)]


class FakeCodec:
    """Identity codec: a frame in is a frame out."""

    def __init__(self, *args, **kwargs) -> None:
        pass

    def encode(self, pcm: bytes) -> bytes:
        return pcm

    def decode(self, packet: bytes) -> bytes:
        return packet

    def close(self) -> None:
        pass


class FakeASR(ASRProvider):
    def __init__(self, text: str, language: str = "en") -> None:
        self.text = text
        self.language = language
        self.seen_bytes = 0

    async def transcribe(self, pcm: bytes, sample_rate: int) -> Transcript:
        self.seen_bytes = len(pcm)
        return Transcript(self.text, self.language)


class FakeLLM(LLMProvider):
    """Replays canned chunks. A chunk may be a ToolCall to exercise tool use."""

    def __init__(self, chunks: list, *, then: list | None = None) -> None:
        # `then` is what the second pass returns, after the tools have run.
        self.rounds = [chunks] + ([then] if then is not None else [])
        self.messages: list[dict] = []
        self.calls: list[list[dict] | None] = []

    async def complete(
        self, messages: list[dict], tools: list[dict] | None = None
    ) -> AsyncIterator:
        self.messages = messages
        self.calls.append(tools)
        chunks = self.rounds.pop(0) if self.rounds else []
        for chunk in chunks:
            yield chunk


class FakeTTS(TTSProvider):
    def __init__(self) -> None:
        self.spoken: list[str] = []
        self.languages: list[str | None] = []

    async def synthesize(self, text: str, language: str | None = None) -> bytes:
        self.spoken.append(text)
        self.languages.append(language)
        return b"audio:" + text.encode()


def build_config(tmp_path) -> Config:
    return Config(
        server=ServerConfig(),
        audio=AudioConfig(),
        persona=PersonaConfig(),
        asr=ProviderConfig(provider="fake"),
        llm=ProviderConfig(provider="fake"),
        tts=ProviderConfig(provider="fake", options={"effects": {"enabled": False}}),
        memory=MemoryConfig(path=str(tmp_path / "test.db")),
        device=DeviceConfig(),
        root=tmp_path,
    )


@pytest.fixture
def wired(tmp_path, monkeypatch):
    monkeypatch.setattr(session_module, "Encoder", FakeCodec)
    monkeypatch.setattr(session_module, "Decoder", FakeCodec)

    async def fake_transcode(data: bytes, *, sample_rate: int, filter_chain=None) -> bytes:
        # Two frames' worth of silence, so framing and pacing are exercised.
        return b"\x00" * (FRAME_BYTES * 2)

    monkeypatch.setattr(session_module, "transcode", fake_transcode)

    config = build_config(tmp_path)
    socket = FakeSocket()
    asr = FakeASR("How much humour do you have left?")
    llm = FakeLLM(["[confident] Seventy five percent. ", "Want it lower?"])
    tts = FakeTTS()
    memory = Memory(config.resolve(config.memory.path))

    session = Session(
        socket,
        device_id="aa:bb:cc:dd:ee:ff",
        config=config,
        asr=asr,
        llm=llm,
        tts=tts,
        memory=memory,
        persona=Persona(),
    )
    yield session, socket, asr, llm, tts, memory
    memory.close()


async def speak_one_turn(session: Session, seconds: float = 2.0) -> None:
    await session._on_text(json.dumps({"type": "hello", "version": 1}))
    await session._on_text(
        json.dumps({"type": "listen", "state": "start", "mode": "manual"})
    )
    # Non-silent audio, so the silence fallback does not close the turn early.
    frame = b"\x40\x10" * (FRAME_BYTES // 2)
    for _ in range(int(seconds * 1000 / 60)):
        await session._on_binary(frame)
    await session._on_text(json.dumps({"type": "listen", "state": "stop"}))
    assert session._reply_task is not None
    await session._reply_task


@pytest.mark.asyncio
async def test_handshake_answers_with_server_hello(wired):
    session, socket, *_ = wired
    await session._on_text(json.dumps({"type": "hello", "version": 1}))
    hello = socket.texts()[0]
    assert hello["type"] == "hello"
    assert hello["transport"] == "websocket"
    assert hello["session_id"] == session.session_id
    assert hello["audio_params"]["sample_rate"] == 16000


@pytest.mark.asyncio
async def test_full_turn_emits_protocol_in_order(wired):
    session, socket, asr, llm, tts, _ = wired
    await speak_one_turn(session)

    order = [
        (m.get("type"), m.get("state")) for m in socket.texts()
    ]
    assert ("hello", None) in order
    assert order.index(("stt", None)) < order.index(("tts", "start"))
    assert order.index(("tts", "start")) < order.index(("tts", "stop"))

    emotion = next(m for m in socket.texts() if m["type"] == "llm")
    assert emotion["emotion"] == "confident"

    # The tag must never reach the speech engine.
    assert not any("[confident]" in s for s in tts.spoken)
    assert "Seventy five percent." in " ".join(tts.spoken)
    assert socket.audio_frames(), "no audio was streamed to the device"


@pytest.mark.asyncio
async def test_utterance_reaches_asr_intact(wired):
    session, _, asr, *_ = wired
    await speak_one_turn(session, seconds=1.2)
    # 1.2 s of 16 kHz 16-bit mono, within one frame of tolerance.
    assert abs(asr.seen_bytes - int(1.2 * 16000 * 2)) <= FRAME_BYTES


@pytest.mark.asyncio
async def test_turn_is_persisted_for_the_next_one(wired):
    session, _, _, llm, _, memory = wired
    await speak_one_turn(session)

    turns = await memory.recent("aa:bb:cc:dd:ee:ff", 10)
    assert [t["role"] for t in turns] == ["user", "assistant"]
    assert "Seventy five percent" in turns[1]["content"]
    # The persona must be the first thing the model sees.
    assert llm.messages[0]["role"] == "system"
    assert "TARS" in llm.messages[0]["content"]


@pytest.mark.asyncio
async def test_an_aliased_terminal_shares_the_memory(wired):
    session, _, _, llm, _, memory = wired
    await memory.append("aa:bb:cc:dd:ee:01", "user", "Remember the blue mug.")
    session.config.memory.aliases = {"AA:BB:CC:DD:EE:FF": "aa:bb:cc:dd:ee:01"}
    session._memory_id = session.config.memory.memory_id(session.device_id)
    await speak_one_turn(session)

    assert any("blue mug" in str(m.get("content")) for m in llm.messages)
    assert await memory.recent("aa:bb:cc:dd:ee:ff", 10) == []
    shared = await memory.recent("aa:bb:cc:dd:ee:01", 10)
    assert [t["role"] for t in shared] == ["user", "user", "assistant"]


@pytest.mark.asyncio
async def test_short_noise_does_not_start_a_turn(wired):
    session, socket, asr, *_ = wired
    await session._on_text(json.dumps({"type": "hello", "version": 1}))
    await session._on_text(json.dumps({"type": "listen", "state": "start"}))
    await session._on_binary(b"\x40\x10" * (FRAME_BYTES // 2))
    await session._on_text(json.dumps({"type": "listen", "state": "stop"}))
    await asyncio.sleep(0)
    assert session._reply_task is None
    assert not any(m["type"] == "stt" for m in socket.texts())


@pytest.mark.asyncio
async def test_realtime_mode_keeps_listening_after_a_reply(wired):
    # Device-side AEC puts the board in realtime mode, where it streams
    # continuously and never sends another "listen start". If the server does
    # not reopen capture itself, the board goes deaf after one exchange.
    session, _, _, _, _, _ = wired
    await session._on_text(json.dumps({"type": "hello", "version": 1}))
    await session._on_text(
        json.dumps({"type": "listen", "state": "start", "mode": "realtime"})
    )
    frame = b"\x40\x10" * (FRAME_BYTES // 2)
    for _ in range(34):
        await session._on_binary(frame)
    await session._finalize_utterance()
    await session._reply_task

    # Capture comes back on its own, but only once playback has drained.
    session._speech_ends_at = 0.0
    for _ in range(40):
        if session._listening:
            break
        await asyncio.sleep(0.05)
    assert session._listening is True
    assert session._mode == "realtime"


@pytest.mark.asyncio
async def test_turn_based_mode_waits_for_the_board(wired):
    session, _, _, _, _, _ = wired
    await session._on_text(json.dumps({"type": "hello", "version": 1}))
    await session._on_text(
        json.dumps({"type": "listen", "state": "start", "mode": "auto"})
    )
    frame = b"\x40\x10" * (FRAME_BYTES // 2)
    for _ in range(34):
        await session._on_binary(frame)
    await session._on_text(json.dumps({"type": "listen", "state": "stop"}))
    await session._reply_task

    # The board sends its own listen start for the next turn.
    assert session._listening is False


@pytest.mark.asyncio
async def test_capture_reopens_only_after_playback_drains(wired, monkeypatch):
    # TARS was transcribing his own voice: capture reopened at "tts stop",
    # while the board still had buffered audio to play, and Whisper turned the
    # tail into "Oh." -- which started another turn, and another.
    session, _, _, _, _, _ = wired
    await session._on_text(json.dumps({"type": "hello", "version": 1}))
    await session._on_text(
        json.dumps({"type": "listen", "state": "start", "mode": "realtime"})
    )
    frame = b"\x40\x10" * (FRAME_BYTES // 2)
    for _ in range(34):
        await session._on_binary(frame)
    await session._finalize_utterance()
    await session._reply_task

    # The reply is still playing, so the microphone must stay shut.
    assert session._listening is False
    assert session._speech_ends_at > 0

    # Once it has drained, capture comes back on its own.
    session._speech_ends_at = 0.0
    await asyncio.sleep(0.05)
    for _ in range(40):
        if session._listening:
            break
        await asyncio.sleep(0.05)
    assert session._listening is True


@pytest.mark.asyncio
async def test_noise_without_speech_is_not_a_turn(wired):
    # A couple of loud frames are room noise, not an utterance; without this
    # guard Whisper invents words to fill them.
    session, socket, _, _, _, _ = wired
    await session._on_text(json.dumps({"type": "hello", "version": 1}))
    await session._on_text(json.dumps({"type": "listen", "state": "start"}))

    loud = b"\x40\x10" * (FRAME_BYTES // 2)
    quiet = b"\x00" * FRAME_BYTES
    for _ in range(3):
        await session._on_binary(loud)
    for _ in range(30):
        await session._on_binary(quiet)
    await session._on_text(json.dumps({"type": "listen", "state": "stop"}))

    assert session._reply_task is None
    assert not any(m["type"] == "stt" for m in socket.texts())


@pytest.mark.asyncio
async def test_reply_is_spoken_in_the_language_it_was_asked_in(wired):
    # A Polish question answered by an American voice is worse than either --
    # when TARS is answering in Polish. Following the speaker is what "auto"
    # means; a pinned language pins the voice with it.
    session, _, asr, _, tts, _ = wired
    session.config.persona.language = "auto"
    asr.text = "Ile masz humoru?"
    asr.language = "pl"

    await session._on_text(json.dumps({"type": "hello", "version": 1}))
    await session._on_text(json.dumps({"type": "listen", "state": "start"}))
    frame = b"\x40\x10" * (FRAME_BYTES // 2)
    for _ in range(34):
        await session._on_binary(frame)
    await session._on_text(json.dumps({"type": "listen", "state": "stop"}))
    await session._reply_task

    assert tts.languages, "nothing was spoken"
    assert set(tts.languages) == {"pl"}


# ------------------------------------------------------- house control wiring


class SpyHome:
    """Stands in for HomeAssistant: records dispatches, returns canned lines."""

    def __init__(self, outcome: str = "OK: desk_lamp is now on") -> None:
        self.outcome = outcome
        self.dispatched: list[tuple[str, dict]] = []
        self.switches = {"desk_lamp": object()}
        self.covers: dict = {}
        self.climate = {"office": object()}

    def tool_schemas(self) -> list[dict]:
        return [{"type": "function", "function": {"name": "set_switch"}}]

    def mentioned(self, text: str) -> str | None:
        return "backlight" if "backlight" in text.lower() else None

    async def dispatch(self, name: str, arguments: dict) -> str:
        self.dispatched.append((name, arguments))
        return self.outcome


def wire_home(wired, llm: FakeLLM, home: SpyHome) -> Session:
    session, socket, asr, _, tts, memory = wired
    session._llm = llm
    session._home = home
    return session


@pytest.mark.asyncio
async def test_a_successful_command_runs_the_tool_without_a_second_call(
    wired, monkeypatch
):
    """The model narrates the action in the same reply that requests it, so a
    write that worked costs nothing extra -- latency stays where it was."""
    session, *_ = wired
    call = ToolCall(id="c1", name="set_switch",
                    arguments={"device": "desk_lamp", "state": "on"})
    llm = FakeLLM(["[confident] Zapalam lampke.", call])
    home = SpyHome()
    wire_home(wired, llm, home)

    await speak_one_turn(session)

    assert home.dispatched == [
        ("set_switch", {"device": "desk_lamp", "state": "on"})
    ]
    # One pass only: the second round would have popped a second element.
    assert len(llm.calls) == 1
    # And the tools were actually offered on that pass.
    assert llm.calls[0] is not None


@pytest.mark.asyncio
async def test_a_reading_earns_a_second_pass_that_carries_the_value(wired):
    session, socket, _, _, tts, _ = wired
    call = ToolCall(id="c2", name="read_sensor", arguments={"sensor": "office"})
    llm = FakeLLM([call], then=["[neutral] Dwadziescia piec stopni."])
    home = SpyHome(outcome="OK: the office -- temperature 25.9C, humidity 52.3%")
    wire_home(wired, llm, home)

    await speak_one_turn(session)

    assert len(llm.calls) == 2
    # The tool result must reach the model, or the number is invented.
    assert any(
        m.get("role") == "tool" and "25.9C" in m.get("content", "")
        for m in llm.messages
    )
    # Second pass must not re-offer the tools, or it reads the sensor twice.
    assert llm.calls[1] is None
    assert any("Dwadziescia piec" in line for line in tts.spoken)


@pytest.mark.asyncio
async def test_a_failed_command_is_not_reported_as_done(wired):
    """TARS confidently confirming a command that went nowhere is the worst
    outcome available here, so a failure always buys a second pass."""
    session, *_ = wired
    call = ToolCall(id="c3", name="set_switch",
                    arguments={"device": "desk_lamp", "state": "on"})
    llm = FakeLLM(["[confident] Zapalam.", call],
                  then=["[concerned] Lampka nie odpowiada."])
    home = SpyHome(outcome="FAILED: the house did not respond (timed out)")
    wire_home(wired, llm, home)

    await speak_one_turn(session)

    assert len(llm.calls) == 2
    assert any(
        m.get("role") == "tool" and m.get("content", "").startswith("FAILED")
        for m in llm.messages
    )


@pytest.mark.asyncio
async def test_no_house_means_no_tools_are_offered(wired):
    session, *_ = wired
    llm = FakeLLM(["[neutral] Nothing to do."])
    session._llm = llm
    session._home = None

    await speak_one_turn(session)

    assert llm.calls == [None]


class SpyRouter:
    """Stands in for ToolRouter: records what it was asked, returns canned calls."""

    def __init__(self, calls=None) -> None:
        self.calls = calls or []
        self.asked: list[str] = []
        self.referents: list[str | None] = []

    async def route(self, text: str, referent: str | None = None, previous=None):
        self.asked.append(text)
        self.referents.append(referent)
        return list(self.calls)


@pytest.mark.asyncio
async def test_the_router_decides_and_the_persona_is_not_offered_tools(wired):
    """The split is the whole point: the persona measured 2/9 at choosing tools
    once a conversation had history, and the schema costs ~870 tokens a turn."""
    session, *_ = wired
    llm = FakeLLM(["[confident] Zapalam lampke."])
    home = SpyHome()
    call = ToolCall(id="r1", name="set_switch",
                    arguments={"device": "desk_lamp", "state": "on"})
    router = SpyRouter([call])
    wire_home(wired, llm, home)
    session._router = router

    await speak_one_turn(session)

    assert router.asked == ["How much humour do you have left?"]
    assert home.dispatched == [("set_switch", {"device": "desk_lamp", "state": "on"})]
    # The persona must not have been handed a tool schema.
    assert llm.calls[0] is None


@pytest.mark.asyncio
async def test_router_abstention_leaves_the_house_alone(wired):
    session, *_ = wired
    llm = FakeLLM(["[neutral] Siedemdziesiat piec procent."])
    home = SpyHome()
    wire_home(wired, llm, home)
    session._router = SpyRouter([])  # no_action

    await speak_one_turn(session)

    assert home.dispatched == []
    assert len(llm.calls) == 1


@pytest.mark.asyncio
async def test_a_dead_router_still_leaves_tars_talking(wired):
    """Losing a lamp is acceptable. Losing the reply is not."""
    session, socket, _, _, tts, _ = wired
    llm = FakeLLM(["[neutral] Bywalo gorzej."])
    home = SpyHome()
    wire_home(wired, llm, home)

    class DeadRouter:
        async def route(self, text, referent=None, previous=None):
            return []  # ToolRouter swallows its own failures

    session._router = DeadRouter()
    await speak_one_turn(session)

    assert any("Bywalo gorzej" in line for line in tts.spoken)
    assert home.dispatched == []


@pytest.mark.asyncio
async def test_the_next_turn_knows_what_it_refers_to(wired):
    """"Turn it off" is how anyone follows up a command, and the router is sent
    no conversation, so the session has to carry the referent itself."""
    session, *_ = wired
    call = ToolCall(id="r1", name="set_switch",
                    arguments={"device": "ceiling_light", "state": "on"})

    class RecordingRouter:
        def __init__(self):
            self.referents = []
            self.calls = [call]

        async def route(self, text, referent=None, previous=None):
            self.referents.append(referent)
            out, self.calls = self.calls, []
            return out

    router = RecordingRouter()
    wire_home(wired, FakeLLM(["[confident] Zapalam."]), SpyHome())
    session._router = router

    await speak_one_turn(session)
    assert router.referents == [None]      # nothing acted on yet
    assert session._last_device == "ceiling_light"

    await speak_one_turn(session)
    assert router.referents[-1] == "ceiling_light"


@pytest.mark.asyncio
async def test_a_failed_action_is_not_offered_as_a_referent(wired):
    session, *_ = wired
    call = ToolCall(id="r1", name="set_switch",
                    arguments={"device": "ceiling_light", "state": "on"})
    wire_home(wired, FakeLLM(["[neutral] Probuje."], then=["[concerned] Nie idzie."]),
              SpyHome(outcome="FAILED: the house did not respond (timed out)"))
    session._router = SpyRouter([call])

    await speak_one_turn(session)
    assert session._last_device is None


@pytest.mark.asyncio
async def test_a_pinned_language_also_pins_the_voice(wired, tmp_path):
    """Speak Polish, get an English answer -- but the voice is chosen from the
    transcript, so without this the English comes out in a Polish accent."""
    session, _, asr, _, tts, _ = wired
    session.config.persona.language = "en"
    asr.text, asr.language = "Zapal lampke na biurku.", "pl"

    await speak_one_turn(session)
    assert tts.languages and set(tts.languages) == {"en"}


@pytest.mark.asyncio
async def test_auto_still_follows_the_speaker(wired):
    session, _, asr, _, tts, _ = wired
    session.config.persona.language = "auto"
    asr.text, asr.language = "Zapal lampke na biurku.", "pl"

    await speak_one_turn(session)
    assert set(tts.languages) == {"pl"}


@pytest.mark.asyncio
async def test_an_audition_speaks_with_the_trial_voice_and_leaves_no_trace(
    wired, monkeypatch
):
    """Voice tuning plays samples through the board. A sample is not a turn:
    it must not reach memory, and must not leave the board deaf afterwards."""
    session, socket, _, _, shipping, memory = wired
    chains: list[str | None] = []

    async def spy_transcode(data: bytes, *, sample_rate: int, filter_chain=None) -> bytes:
        chains.append(filter_chain)
        return b"\x00" * (FRAME_BYTES * 2)

    monkeypatch.setattr(session_module, "transcode", spy_transcode)
    await session._on_text(json.dumps({"type": "hello", "version": 1}))
    await session._on_text(
        json.dumps({"type": "listen", "state": "start", "mode": "realtime"})
    )
    trial = FakeTTS()

    await session.audition(
        "Ninety percent honesty.", trial, VoiceEffects(exciter=4.0, rasp=0.3)
    )

    assert trial.spoken == ["Ninety percent honesty."]
    assert shipping.spoken == []
    assert "aexciter" in chains[0] and "acrusher" in chains[0]
    assert socket.audio_frames()
    assert await memory.recent("aa:bb:cc:dd:ee:ff", 10) == []

    session._speech_ends_at = 0.0
    for _ in range(40):
        if session._listening:
            break
        await asyncio.sleep(0.05)
    assert session._listening is True


@pytest.mark.asyncio
async def test_that_s_all_tars_says_goodbye_and_hangs_up(wired, monkeypatch):
    """Closing the socket is what puts the board back to wake-word-only
    listening. The goodbye costs no tokens and is not remembered."""
    session, socket, asr, llm, tts, memory = wired
    monkeypatch.setattr(session_module, "_PLAYBACK_DRAIN_S", 0.0)
    asr.text = "That's all, TARS."

    await speak_one_turn(session)

    assert tts.spoken == ["Standing by."]
    assert llm.calls == []
    assert await memory.recent("aa:bb:cc:dd:ee:ff", 10) == []
    assert socket.closed is True


@pytest.mark.asyncio
async def test_a_listen_start_after_the_goodbye_does_not_stop_the_hang_up(wired, monkeypatch):
    # A turn-based board reopens capture once "Standing by." has played,
    # while the server is still waiting out the drain before it closes.
    session, socket, asr, *_ = wired
    monkeypatch.setattr(session_module, "_PLAYBACK_DRAIN_S", 0.3)
    asr.text = "That's all, TARS."
    await session._on_text(json.dumps({"type": "hello", "version": 1}))
    await session._on_text(json.dumps({"type": "listen", "state": "start", "mode": "auto"}))
    frame = b"@" * (FRAME_BYTES // 2)
    for _ in range(30):
        await session._on_binary(frame)
    await session._on_text(json.dumps({"type": "listen", "state": "stop"}))
    reply = session._reply_task
    await asyncio.sleep(0.1)
    await session._on_text(json.dumps({"type": "listen", "state": "start", "mode": "auto"}))
    await reply
    assert socket.closed is True


@pytest.mark.asyncio
async def test_calm_mode_by_voice_switches_the_persona_without_the_llm(wired):
    session, socket, asr, llm, tts, memory = wired
    asr.text = "TARS, calm mode."

    await speak_one_turn(session)

    assert tts.spoken == ["Calm mode."]
    assert session._persona.style == "calm"
    assert llm.calls == []
    assert await memory.recent("aa:bb:cc:dd:ee:ff", 10) == []
    assert socket.closed is False

    # The next ordinary turn is answered in the new voice.
    asr.text = "How are you?"
    await speak_one_turn(session)
    assert "Answer what was asked, then stop." in llm.messages[0]["content"]
    # The reminder comes after the history, right before the model answers.
    assert llm.messages[-1]["role"] == "system"
    assert "Style reminder" in llm.messages[-1]["content"]


@pytest.mark.asyncio
async def test_classic_sends_no_style_reminder(wired):
    session, _, _, llm, _, _ = wired
    await speak_one_turn(session)
    assert llm.messages[-1]["role"] == "user"


@pytest.mark.asyncio
async def test_humour_by_voice_moves_only_the_dial(wired):
    session, _, asr, llm, tts, _ = wired
    asr.text = "Humour 30 percent."
    await speak_one_turn(session)
    assert tts.spoken == ["Humour setting 30 percent."]
    assert session._persona.humor == 30
    assert session._persona.style == "classic"
    assert llm.calls == []


@pytest.mark.asyncio
async def test_an_ordinary_turn_leaves_the_line_open(wired):
    session, socket, *_ = wired
    await speak_one_turn(session)
    assert socket.closed is False


@pytest.mark.asyncio
async def test_a_turn_that_never_falls_silent_says_so(wired, caplog):
    """A room louder than the silence threshold keeps the turn open until the
    length cap, and the board looks deaf meanwhile. That must be visible in
    the log without turning on DEBUG."""
    session, *_ = wired
    await session._on_text(json.dumps({"type": "hello", "version": 1}))
    await session._on_text(
        json.dumps({"type": "listen", "state": "start", "mode": "realtime"})
    )
    hum = b"\x40\x10" * (FRAME_BYTES // 2)  # steady, above the silence line
    with caplog.at_level("INFO", logger="tars.session"):
        for _ in range(int(11 * 1000 / 60)):
            await session._on_binary(hum)
    reports = [r for r in caplog.messages if "turn still open after 10s" in r]
    assert len(reports) == 1


# --------------------------------------------- claims the router did not back


def test_an_announced_switch_is_recognised_as_a_claim():
    for said in ("On.", "Off.", "Turning it on.", "Switching the lamp off.",
                 "Zapalam lampke.", "Włączam.", "Checking. Give me a moment."):
        assert session_module.claims_action(said), said


def test_ordinary_talk_is_not_a_claim():
    # From the 2026-10-03 conversation: the replies where the router rightly
    # did nothing must not earn a correction.
    for said in ("I don't have access to your PC.", "Noted.",
                 "I didn't turn anything down.", "No.",
                 "I can turn it on or off, but I cannot change its color.",
                 "Humour setting is at seventy."):
        assert not session_module.claims_action(said), said


@pytest.mark.asyncio
async def test_a_claimed_switch_that_never_happened_is_corrected_aloud(wired):
    """Seen on real hardware: the persona said "On." while the router could
    not tell which device was meant. Nothing moved, and next turn TARS
    insisted he had switched it, because his own claim was all the history
    held."""
    session, socket, _, _, tts, memory = wired
    wire_home(wired, FakeLLM(["[confident] On."]), SpyHome())
    session._router = SpyRouter([])

    await speak_one_turn(session)

    assert tts.spoken[0] == "On."
    assert tts.spoken[-1].startswith("Correction: nothing in the house changed")
    stored = await memory.recent("aa:bb:cc:dd:ee:ff", 10)
    assert any("Correction" in (m.get("content") or "") for m in stored)


@pytest.mark.asyncio
async def test_a_claim_the_router_backed_is_not_corrected(wired):
    session, _, _, _, tts, _ = wired
    call = ToolCall(id="r1", name="set_switch",
                    arguments={"device": "desk_lamp", "state": "on"})
    wire_home(wired, FakeLLM(["[confident] On."]), SpyHome())
    session._router = SpyRouter([call])

    await speak_one_turn(session)

    assert not any("Correction" in line for line in tts.spoken)


@pytest.mark.asyncio
async def test_plain_conversation_is_not_corrected(wired):
    session, _, _, _, tts, _ = wired
    wire_home(wired, FakeLLM(["[neutral] Bywalo gorzej."]), SpyHome())
    session._router = SpyRouter([])

    await speak_one_turn(session)

    assert not any("Correction" in line for line in tts.spoken)


@pytest.mark.asyncio
async def test_the_router_hears_the_previous_sentence(wired):
    """"Set the backlight to green" touched nothing, so the last device still
    named the ceiling light, and "okay, turn it on" could not be resolved."""
    session, _, asr, *_ = wired
    seen = []

    class Recording:
        async def route(self, text, referent=None, previous=None):
            seen.append(previous)
            return []

    wire_home(wired, FakeLLM(["[neutral] Hm."]), SpyHome())
    session._router = Recording()

    asr.text = "Set the backlight to green."
    await speak_one_turn(session)
    asr.text = "Okay then, turn it on."
    await speak_one_turn(session)

    assert seen == [None, "Set the backlight to green."]


@pytest.mark.asyncio
async def test_a_device_named_but_not_touched_becomes_the_referent(wired):
    """Measured twice on the real router: with the ceiling light as the last
    device, "okay then, turn it on" after a sentence about the backlight
    switched the ceiling light, whatever the context wording said."""
    session, _, asr, *_ = wired
    seen = []

    class Recording:
        async def route(self, text, referent=None, previous=None):
            seen.append(referent)
            return []

    wire_home(wired, FakeLLM(["[neutral] Hm."]), SpyHome())
    session._router = Recording()
    session._last_device = "ceiling_light"

    asr.text = "Can you set my PC backlight to green?"
    await speak_one_turn(session)
    asr.text = "Okay then, turn it on."
    await speak_one_turn(session)

    assert seen == ["ceiling_light", "backlight"]
