"""Provider interfaces.

ASR, LLM and TTS are swapped by config, never by editing call sites. Anything
that speaks OpenAI's HTTP dialect -- Gemini's compatibility endpoint, Ollama,
a local faster-whisper server -- drops in without new code.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from collections.abc import AsyncIterator
from dataclasses import dataclass
from typing import Any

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
    def complete(self, messages: list[Message]) -> AsyncIterator[str]:
        """Yield reply text deltas as they arrive."""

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
