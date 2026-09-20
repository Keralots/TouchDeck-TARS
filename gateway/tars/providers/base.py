"""Provider interfaces.

ASR, LLM and TTS are swapped by config, never by editing call sites. Anything
that speaks OpenAI's HTTP dialect -- Gemini's compatibility endpoint, Ollama,
a local faster-whisper server -- drops in without new code.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from collections.abc import AsyncIterator
from typing import Any

Message = dict[str, Any]


class ProviderUnavailable(Exception):
    """The backing service failed. Sessions degrade rather than die."""


class ASRProvider(ABC):
    @abstractmethod
    async def transcribe(self, pcm: bytes, sample_rate: int) -> str:
        """Mono s16le PCM in, text out. Empty string means nothing was said."""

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
    async def synthesize(self, text: str) -> bytes:
        """Text in, encoded audio out. Any format ffmpeg can read."""

    async def aclose(self) -> None:
        return None
