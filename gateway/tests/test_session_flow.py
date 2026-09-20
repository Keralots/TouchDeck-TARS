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
from tars.providers.base import ASRProvider, LLMProvider, Transcript, TTSProvider
from tars.session import Session

FRAME_BYTES = 16000 * 60 // 1000 * 2


class FakeSocket:
    """Minimal stand-in for a websockets connection."""

    def __init__(self) -> None:
        self.sent: list[str | bytes] = []

    async def send(self, payload: str | bytes) -> None:
        self.sent.append(payload)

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
    def __init__(self, chunks: list[str]) -> None:
        self.chunks = chunks
        self.messages: list[dict] = []

    async def complete(self, messages: list[dict]) -> AsyncIterator[str]:
        self.messages = messages
        for chunk in self.chunks:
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
    # A Polish question answered by an American voice is worse than either.
    session, _, asr, _, tts, _ = wired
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
