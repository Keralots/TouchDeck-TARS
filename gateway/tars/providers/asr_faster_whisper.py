"""Whisper running in-process on the VM.

Chosen over an HTTP sidecar on purpose: audio never leaves the machine, there
is no second service to supervise, and a turn saves the serialise/POST/parse
round trip. The cost is a heavyweight optional dependency, so it lives behind
the ``asr-local`` extra.

On a 6-core CPU, ``small.en`` with int8 quantisation transcribes a short
utterance in well under a second. ``base.en`` is roughly twice as fast and
noticeably worse with names.
"""

from __future__ import annotations

import asyncio
import logging
from typing import Any

import numpy as np

from .base import ASRProvider, ProviderUnavailable, Transcript

log = logging.getLogger(__name__)


class FasterWhisperASR(ASRProvider):
    def __init__(
        self,
        model: str = "small.en",
        device: str = "cpu",
        compute_type: str = "int8",
        language: str | None = "en",
        beam_size: int = 5,
        vad_filter: bool = True,
        download_root: str | None = None,
    ) -> None:
        self._model_name = model
        self._device = device
        self._compute_type = compute_type
        self._language = language
        self._beam_size = beam_size
        self._vad_filter = vad_filter
        self._download_root = download_root
        self._model: Any | None = None
        self._load_lock = asyncio.Lock()

    async def _ensure_model(self) -> Any:
        if self._model is not None:
            return self._model
        async with self._load_lock:
            if self._model is not None:
                return self._model
            try:
                from faster_whisper import WhisperModel
            except ImportError as exc:
                raise ProviderUnavailable(
                    "faster-whisper is not installed "
                    '(pip install -e ".[asr-local]")'
                ) from exc

            log.info(
                "loading whisper %s on %s (%s)",
                self._model_name,
                self._device,
                self._compute_type,
            )
            # First call downloads the weights, which can take a minute; keep it
            # off the event loop so pings and the device socket stay alive.
            self._model = await asyncio.to_thread(
                WhisperModel,
                self._model_name,
                device=self._device,
                compute_type=self._compute_type,
                download_root=self._download_root,
            )
            log.info("whisper ready")
            return self._model

    async def transcribe(self, pcm: bytes, sample_rate: int) -> Transcript:
        if not pcm:
            return Transcript("")
        if sample_rate != 16000:
            # faster-whisper resamples internally, but only from a file; raw
            # arrays are assumed to be 16 kHz, so refuse rather than garble.
            raise ProviderUnavailable(
                f"expected 16 kHz audio, got {sample_rate} Hz"
            )

        model = await self._ensure_model()
        samples = np.frombuffer(pcm, dtype=np.int16).astype(np.float32) / 32768.0

        def run() -> Transcript:
            segments, info = model.transcribe(
                samples,
                language=self._language,
                beam_size=self._beam_size,
                vad_filter=self._vad_filter,
                condition_on_previous_text=False,
            )
            text = " ".join(segment.text.strip() for segment in segments).strip()
            detected = getattr(info, "language", None) or self._language
            return Transcript(text=text, language=detected)

        try:
            return await asyncio.to_thread(run)
        except Exception as exc:
            raise ProviderUnavailable(f"whisper failed: {exc}") from exc

    async def warm_up(self) -> None:
        """Load the model before the first person speaks."""
        await self._ensure_model()
