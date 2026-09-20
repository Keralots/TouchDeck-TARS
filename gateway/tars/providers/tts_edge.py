"""Microsoft Edge neural TTS -- free, keyless, and fast enough for dialogue.

It is a cloud call, so it is the one part of the stack that leaves the LAN.
Swap in a local engine later if that matters; the interface does not change.
"""

from __future__ import annotations

import logging

from .base import ProviderUnavailable, TTSProvider

log = logging.getLogger(__name__)


class EdgeTTS(TTSProvider):
    def __init__(
        self,
        voice: str = "en-US-AndrewNeural",
        rate: str = "+0%",
        volume: str = "+0%",
        pitch: str = "+0Hz",
        voices: dict[str, str] | None = None,
    ) -> None:
        self._voice = voice
        self._voices = {k.lower(): v for k, v in (voices or {}).items()}
        self._rate = rate
        self._volume = volume
        self._pitch = pitch

    async def synthesize(self, text: str, language: str | None = None) -> bytes:
        text = text.strip()
        if not text:
            return b""
        try:
            import edge_tts
        except ImportError as exc:
            raise ProviderUnavailable(
                "edge-tts is not installed (pip install edge-tts)"
            ) from exc

        voice = self._voices.get((language or "").lower(), self._voice)
        communicate = edge_tts.Communicate(
            text,
            voice,
            rate=self._rate,
            volume=self._volume,
            pitch=self._pitch,
        )
        chunks: list[bytes] = []
        try:
            async for event in communicate.stream():
                if event["type"] == "audio":
                    chunks.append(event["data"])
        except Exception as exc:  # edge-tts raises a grab-bag of network errors
            raise ProviderUnavailable(f"Edge TTS failure: {exc}") from exc

        if not chunks:
            raise ProviderUnavailable("Edge TTS returned no audio")
        return b"".join(chunks)
