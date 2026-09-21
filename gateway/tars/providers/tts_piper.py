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
    "pl_PL-bass-high": "pl/pl_PL/bass/high",
    "pl_PL-darkman-medium": "pl/pl_PL/darkman/medium",
    "pl_PL-gosia-medium": "pl/pl_PL/gosia/medium",
    "pl_PL-mc_speech-medium": "pl/pl_PL/mc_speech/medium",
    "pl_PL-mls_6892-low": "pl/pl_PL/mls_6892/low",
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
        voices: dict[str, str] | None = None,
    ) -> None:
        self._voice_name = voice
        # Per-language overrides, keyed by ISO 639-1. A Polish sentence read by
        # an American voice is worse than either.
        self._voices = {k.lower(): v for k, v in (voices or {}).items()}
        self._voice_dir = Path(voice_dir or Path.home() / "piper-voices")
        # length_scale below 1 speaks faster. Piper's own rate control is
        # cleaner than resampling after the fact, so prefer it over ffmpeg.
        self._length_scale = length_scale
        self._noise_scale = noise_scale
        self._noise_w_scale = noise_w_scale
        self._loaded: dict[str, Any] = {}
        self._load_lock = asyncio.Lock()

    def _voice_for(self, language: str | None) -> str:
        if not language:
            return self._voice_name
        return self._voices.get(language.lower(), self._voice_name)

    def _model_path(self, voice_name: str) -> Path:
        model = self._voice_dir / f"{voice_name}.onnx"
        if model.exists():
            return model

        location = _KNOWN_VOICES.get(voice_name)
        if not location:
            raise ProviderUnavailable(
                f"no model at {model} and '{voice_name}' is not one of the "
                f"known voices: {', '.join(sorted(_KNOWN_VOICES))}"
            )

        self._voice_dir.mkdir(parents=True, exist_ok=True)
        for suffix in ("", ".json"):
            url = f"{_VOICE_BASE}/{location}/{voice_name}.onnx{suffix}"
            target = Path(str(model) + suffix)
            log.info("downloading piper voice %s", target.name)
            urllib.request.urlretrieve(url, target)
        return model

    async def _ensure_voice(self, voice_name: str) -> Any:
        if voice_name in self._loaded:
            return self._loaded[voice_name]
        async with self._load_lock:
            if voice_name in self._loaded:
                return self._loaded[voice_name]
            try:
                from piper import PiperVoice
            except ImportError as exc:
                raise ProviderUnavailable(
                    'piper-tts is not installed (pip install -e ".[tts-local]")'
                ) from exc

            model = await asyncio.to_thread(self._model_path, voice_name)
            log.info("loading piper voice %s", voice_name)
            voice = await asyncio.to_thread(PiperVoice.load, str(model))
            self._loaded[voice_name] = voice
            log.info("piper voice %s ready", voice_name)
            return voice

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

    async def synthesize(self, text: str, language: str | None = None) -> bytes:
        text = text.strip()
        if not text:
            return b""

        voice = await self._ensure_voice(self._voice_for(language))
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
        """Load every configured voice before anyone speaks.

        Loading on first use would put the cost in the middle of a reply, and
        in a bilingual setup that happens again the first time the language
        switches.
        """
        for name in {self._voice_name, *self._voices.values()}:
            try:
                await self._ensure_voice(name)
            except Exception:
                log.exception("could not preload piper voice %s", name)
        await self.synthesize("Systems nominal.")
