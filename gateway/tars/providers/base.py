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


@dataclass(frozen=True)
class Transcript:
    """What was said, and which language it was said in.

    The language travels with the text because it decides which voice answers:
    a Polish sentence read by an American voice is worse than either.
    """

    text: str
    language: str | None = None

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
