"""Piper: neural TTS running locally on the VM.

Edge TTS is a client for a Microsoft cloud service -- there is no offline mode
-- so every sentence costs a network round trip whose latency we do not
control. Piper runs in-process from an ONNX model.

Measured on this VM (6 vCPU, no GPU) against a 3.9 s line:

    edge / Andrew            0.36 s   12.9x realtime, network-dependent
    piper / ryan-high        1.23 s    3.1x
    piper / ryan-medium      0.20 s   19.8x
    piper / alan-medium      0.29 s   18.4x

The medium models are the sweet spot; `high` costs three times the time for a
difference the board's small speaker will not reproduce anyway.
"""

from __future__ import annotations

import asyncio
import logging
import urllib.request
from pathlib import Path
from typing import Any

from ..audio import pcm_to_wav
from .base import ProviderUnavailable, TTSProvider

log = logging.getLogger(__name__)

_VOICE_BASE = "https://huggingface.co/rhasspy/piper-voices/resolve/main"

# Where each known voice lives in the upstream tree, so a voice name is enough
# to configure. Anything else must be downloaded by hand into voice_dir.
_KNOWN_VOICES = {
    "en_US-ryan-high": "en/en_US/ryan/high",
    "en_US-ryan-medium": "en/en_US/ryan/medium",
    "en_US-ryan-low": "en/en_US/ryan/low",
    "en_GB-alan-medium": "en/en_GB/alan/medium",
    "en_GB-alan-low": "en/en_GB/alan/low",
    "en_US-hfc_male-medium": "en/en_US/hfc_male/medium",
    "en_US-joe-medium": "en/en_US/joe/medium",
    "en_US-lessac-medium": "en/en_US/lessac/medium",
}


class PiperTTS(TTSProvider):
    def __init__(
        self,
        voice: str = "en_US-ryan-medium",
        voice_dir: str | None = None,
        length_scale: float | None = None,
        noise_scale: float | None = None,
        noise_w_scale: float | None = None,
    ) -> None:
        self._voice_name = voice
        self._voice_dir = Path(voice_dir or Path.home() / "piper-voices")
        # length_scale below 1 speaks faster. Piper's own rate control is
        # cleaner than resampling after the fact, so prefer it over ffmpeg.
        self._length_scale = length_scale
        self._noise_scale = noise_scale
        self._noise_w_scale = noise_w_scale
        self._voice: Any | None = None
        self._load_lock = asyncio.Lock()

    def _model_path(self) -> Path:
        model = self._voice_dir / f"{self._voice_name}.onnx"
        if model.exists():
            return model

        location = _KNOWN_VOICES.get(self._voice_name)
        if not location:
            raise ProviderUnavailable(
                f"no model at {model} and '{self._voice_name}' is not one of the "
                f"known voices: {', '.join(sorted(_KNOWN_VOICES))}"
            )

        self._voice_dir.mkdir(parents=True, exist_ok=True)
        for suffix in ("", ".json"):
            url = f"{_VOICE_BASE}/{location}/{self._voice_name}.onnx{suffix}"
            target = Path(str(model) + suffix)
            log.info("downloading piper voice %s", target.name)
            urllib.request.urlretrieve(url, target)
        return model

    async def _ensure_voice(self) -> Any:
        if self._voice is not None:
            return self._voice
        async with self._load_lock:
            if self._voice is not None:
                return self._voice
            try:
                from piper import PiperVoice
            except ImportError as exc:
                raise ProviderUnavailable(
                    'piper-tts is not installed (pip install -e ".[tts-local]")'
                ) from exc

            model = await asyncio.to_thread(self._model_path)
            log.info("loading piper voice %s", self._voice_name)
            self._voice = await asyncio.to_thread(PiperVoice.load, str(model))
            log.info("piper ready")
            return self._voice

    def _synthesis_config(self) -> Any | None:
        settings = {
            "length_scale": self._length_scale,
            "noise_scale": self._noise_scale,
            "noise_w_scale": self._noise_w_scale,
        }
        settings = {k: v for k, v in settings.items() if v is not None}
        if not settings:
            return None
        from piper import SynthesisConfig

        return SynthesisConfig(**settings)

    async def synthesize(self, text: str) -> bytes:
        text = text.strip()
        if not text:
            return b""

        voice = await self._ensure_voice()
        config = self._synthesis_config()

        def render() -> bytes:
            kwargs = {"syn_config": config} if config is not None else {}
            chunks = list(voice.synthesize(text, **kwargs))
            if not chunks:
                return b""
            pcm = b"".join(chunk.audio_int16_bytes for chunk in chunks)
            # The caller runs everything through ffmpeg, which wants a
            # container so it can sniff the rate rather than guess it.
            return pcm_to_wav(pcm, chunks[0].sample_rate)

        try:
            return await asyncio.to_thread(render)
        except Exception as exc:
            raise ProviderUnavailable(f"piper failed: {exc}") from exc

    async def warm_up(self) -> None:
        """Load the model, and pay the first-synthesis cost, before anyone speaks."""
        await self._ensure_voice()
        await self.synthesize("Systems nominal.")
