"""Provider interfaces.

ASR, LLM and TTS are swapped by config, never by editing call sites. Anything
that speaks OpenAI's HTTP dialect -- Gemini's compatibility endpoint, Ollama,
a local faster-whisper server -- drops in without new code.
"""

from __future__ import annotations

import json
import logging
from abc import ABC, abstractmethod
from collections.abc import AsyncIterator
from dataclasses import dataclass, field
from typing import Any

log = logging.getLogger(__name__)

Message = dict[str, Any]


# Providers disagree about how to name a language: Groq's verbose_json says
# "english", faster-whisper says "en". Everything downstream keys on ISO 639-1,
# so normalise at the edge -- a mismatch here silently picks the wrong voice,
# which sounds like a bad accent rather than a bug.
_LANGUAGE_NAMES = {
    "english": "en",
    "polish": "pl",
    "german": "de",
    "french": "fr",
    "spanish": "es",
    "italian": "it",
    "ukrainian": "uk",
    "russian": "ru",
    "czech": "cs",
    "slovak": "sk",
}


def normalise_language(value: str | None) -> str | None:
    """Reduce a provider's language label to an ISO 639-1 code."""
    if not value:
        return None
    cleaned = value.strip().lower()
    if not cleaned:
        return None
    if cleaned in _LANGUAGE_NAMES:
        return _LANGUAGE_NAMES[cleaned]
    # "en", "en-US" and "en_US" all mean the same thing to us.
    code = cleaned.replace("_", "-").split("-")[0]
    return code if len(code) == 2 else cleaned


@dataclass(frozen=True)
class Transcript:
    """What was said, and which language it was said in.

    The language travels with the text because it decides which voice answers:
    a Polish sentence read by an American voice is worse than either.
    """

    text: str
    language: str | None = None

    def __post_init__(self) -> None:
        object.__setattr__(self, "language", normalise_language(self.language))

    def __bool__(self) -> bool:
        return bool(self.text.strip())


@dataclass(frozen=True)
class ToolCall:
    """One function the model decided to call.

    Streamed tool calls arrive as fragments -- the name in one chunk, the
    arguments JSON a character at a time across many more -- so a call is only
    emitted once its stream has finished and the JSON parses. A model that
    truncates mid-argument produces nothing rather than a half-command, which
    for something wired to the lights is the right way to fail.
    """

    id: str
    name: str
    arguments: dict[str, Any] = field(default_factory=dict)


def parse_tool_calls(fragments: dict[int, dict[str, Any]]) -> list[ToolCall]:
    """Turn accumulated streaming fragments into complete tool calls."""
    calls: list[ToolCall] = []
    for index in sorted(fragments):
        fragment = fragments[index]
        name = fragment.get("name")
        if not name:
            continue
        raw = fragment.get("arguments") or "{}"
        try:
            arguments = json.loads(raw) if raw.strip() else {}
        except json.JSONDecodeError:
            log.warning("discarding tool call %s with unparsable arguments %r",
                        name, raw[:160])
            continue
        if not isinstance(arguments, dict):
            log.warning("discarding tool call %s: arguments were not an object",
                        name)
            continue
        calls.append(
            ToolCall(id=fragment.get("id") or f"call_{index}", name=name,
                     arguments=arguments)
        )
    return calls


class ProviderUnavailable(Exception):
    """The backing service failed. Sessions degrade rather than die."""


class ASRProvider(ABC):
    @abstractmethod
    async def transcribe(self, pcm: bytes, sample_rate: int) -> Transcript:
        """Mono s16le PCM in, text plus detected language out."""

    async def aclose(self) -> None:
        return None


class LLMProvider(ABC):
    @abstractmethod
    def complete(
        self, messages: list[Message], tools: list[dict[str, Any]] | None = None
    ) -> AsyncIterator[str | ToolCall]:
        """Yield reply text deltas as they arrive, then any tool calls.

        Text comes first and is yielded as ``str`` so it can be spoken while
        the rest is still being generated. Tool calls arrive last, as
        :class:`ToolCall`, because they are only complete at end of stream.
        """

    async def aclose(self) -> None:
        return None


class TTSProvider(ABC):
    @abstractmethod
    async def synthesize(self, text: str, language: str | None = None) -> bytes:
        """Text in, encoded audio out. Any format ffmpeg can read.

        ``language`` is an ISO 639-1 code from the transcript, letting an
        implementation pick a matching voice. Unknown or missing means the
        default voice.
        """

    async def aclose(self) -> None:
        return None
