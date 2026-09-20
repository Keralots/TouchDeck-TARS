"""XiaoZhi WebSocket protocol messages.

Vendored reference: ``docs/reference/xiaozhi-websocket.md``. The device treats
unknown JSON types as no-ops and logs them, so adding fields is safe; removing
or renaming the ones below is not.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Any, Literal

PROTOCOL_VERSION = 1

# Emotions the firmware knows how to draw. Anything outside this set falls back
# to a neutral face, so the LLM is constrained to it in the system prompt.
EMOTIONS = frozenset(
    {
        "neutral", "happy", "laughing", "funny", "sad", "angry", "crying",
        "loving", "embarrassed", "surprised", "shocked", "thinking", "winking",
        "cool", "relaxed", "delicious", "kissy", "confident", "sleepy",
        "silly", "confused",
    }
)

ListenState = Literal["start", "stop", "detect"]
ListenMode = Literal["auto", "manual", "realtime"]


@dataclass(frozen=True)
class DeviceHello:
    version: int
    transport: str
    features: dict[str, Any]
    audio_params: dict[str, Any]

    @property
    def supports_mcp(self) -> bool:
        return bool(self.features.get("mcp"))

    @property
    def sample_rate(self) -> int:
        return int(self.audio_params.get("sample_rate", 16000))

    @property
    def frame_duration_ms(self) -> int:
        return int(self.audio_params.get("frame_duration", 60))

    @classmethod
    def parse(cls, message: dict[str, Any]) -> "DeviceHello":
        return cls(
            version=int(message.get("version", PROTOCOL_VERSION)),
            transport=str(message.get("transport", "websocket")),
            features=dict(message.get("features") or {}),
            audio_params=dict(message.get("audio_params") or {}),
        )


def server_hello(
    session_id: str, sample_rate: int, frame_duration_ms: int, channels: int = 1
) -> str:
    return json.dumps(
        {
            "type": "hello",
            "transport": "websocket",
            "session_id": session_id,
            "audio_params": {
                "format": "opus",
                "sample_rate": sample_rate,
                "channels": channels,
                "frame_duration": frame_duration_ms,
            },
        }
    )


def stt(session_id: str, text: str) -> str:
    """The recognised user utterance, shown on the LCD before the reply."""
    return json.dumps({"session_id": session_id, "type": "stt", "text": text})


def emotion(session_id: str, name: str) -> str:
    name = name if name in EMOTIONS else "neutral"
    return json.dumps({"session_id": session_id, "type": "llm", "emotion": name})


def tts_start(session_id: str) -> str:
    return json.dumps({"session_id": session_id, "type": "tts", "state": "start"})


def tts_sentence(session_id: str, text: str) -> str:
    return json.dumps(
        {
            "session_id": session_id,
            "type": "tts",
            "state": "sentence_start",
            "text": text,
        }
    )


def tts_stop(session_id: str) -> str:
    return json.dumps({"session_id": session_id, "type": "tts", "state": "stop"})


def alert(session_id: str, status: str, message: str, mood: str = "neutral") -> str:
    return json.dumps(
        {
            "session_id": session_id,
            "type": "alert",
            "status": status,
            "message": message,
            "emotion": mood if mood in EMOTIONS else "neutral",
        }
    )


def mcp(session_id: str, payload: dict[str, Any]) -> str:
    return json.dumps({"session_id": session_id, "type": "mcp", "payload": payload})


def system(session_id: str, command: str) -> str:
    return json.dumps(
        {"session_id": session_id, "type": "system", "command": command}
    )
