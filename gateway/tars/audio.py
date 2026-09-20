"""Audio plumbing: ffmpeg transcoding, framing, and the TARS voice colour."""

from __future__ import annotations

import asyncio
import io
import logging
import math
import shutil
import struct
import wave
from collections.abc import Iterator
from dataclasses import dataclass

log = logging.getLogger(__name__)

FFMPEG = shutil.which("ffmpeg") or "ffmpeg"


class AudioError(Exception):
    pass


@dataclass
class VoiceEffects:
    """Nudges a stock neural voice toward Bill Irwin's delivery.

    Pitch is lowered by resampling and the tempo put back, which shifts the
    formants down too -- that is what makes it read as a larger body rather
    than a slowed-down human.
    """

    enabled: bool = True
    pitch_scale: float = 0.93
    drive: float = 1.4
    highpass_hz: int = 80
    lowpass_hz: int = 7600
    # Grit. Pitch alone makes a voice big and smooth; the film's TARS has an
    # edge to it. `exciter` adds high harmonics (presence, a metallic rasp),
    # `rasp` mixes in quantisation noise. Both are easy to overdo -- past about
    # 0.3 rasp the words start to fray.
    exciter: float = 0.0
    rasp: float = 0.0

    def filter_chain(self, sample_rate: int) -> str | None:
        if not self.enabled:
            return None
        stages: list[str] = []
        if abs(self.pitch_scale - 1.0) > 1e-3:
            # asetrate reinterprets whatever rate the decoder hands us, so the
            # stream must be normalised first. Without this, Edge TTS at 24 kHz
            # gets stretched by 24000/(16000*pitch) instead of 1/pitch -- half
            # again too slow, and it still sounds plausible enough to miss.
            shifted = int(sample_rate * self.pitch_scale)
            stages += [
                f"aresample={sample_rate}",
                f"asetrate={shifted}",
                f"aresample={sample_rate}",
                f"atempo={1.0 / self.pitch_scale:.6f}",
            ]
        if self.exciter > 0:
            stages.append(
                f"aexciter=amount={self.exciter:.2f}:blend={self.exciter:.2f}:freq=2200"
            )
        if self.rasp > 0:
            stages.append(
                f"acrusher=bits=6:mode=log:mix={min(self.rasp, 1.0):.2f}"
            )
        if self.highpass_hz:
            stages.append(f"highpass=f={self.highpass_hz}")
        if self.lowpass_hz:
            stages.append(f"lowpass=f={self.lowpass_hz}")
        if self.drive and self.drive > 1.0:
            stages.append(
                f"acompressor=threshold=-18dB:ratio=3:attack=5:release=120:makeup={self.drive:.2f}"
            )
        stages.append("alimiter=limit=0.95")
        return ",".join(stages) if stages else None


async def transcode(
    data: bytes, *, sample_rate: int, filter_chain: str | None = None
) -> bytes:
    """Decode any ffmpeg-readable audio to mono s16le PCM at ``sample_rate``."""
    args = [FFMPEG, "-hide_banner", "-loglevel", "error", "-i", "pipe:0"]
    if filter_chain:
        args += ["-af", filter_chain]
    args += ["-f", "s16le", "-acodec", "pcm_s16le", "-ac", "1",
             "-ar", str(sample_rate), "pipe:1"]

    try:
        process = await asyncio.create_subprocess_exec(
            *args,
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
    except FileNotFoundError as exc:
        raise AudioError("ffmpeg not found on PATH; install it") from exc

    stdout, stderr = await process.communicate(data)
    if process.returncode != 0:
        raise AudioError(
            f"ffmpeg exited {process.returncode}: "
            f"{stderr.decode('utf-8', 'replace').strip()}"
        )
    return stdout


def pcm_to_wav(pcm: bytes, sample_rate: int, channels: int = 1) -> bytes:
    """Wrap raw PCM for ASR endpoints, which want a container."""
    buffer = io.BytesIO()
    with wave.open(buffer, "wb") as handle:
        handle.setnchannels(channels)
        handle.setsampwidth(2)
        handle.setframerate(sample_rate)
        handle.writeframes(pcm)
    return buffer.getvalue()


def iter_frames(pcm: bytes, frame_bytes: int, pad: bool = True) -> Iterator[bytes]:
    """Split PCM into fixed-size frames.

    Opus refuses partial frames, so the tail is zero-padded rather than dropped
    -- losing up to 60 ms off the end of every reply is audible.
    """
    for offset in range(0, len(pcm), frame_bytes):
        chunk = pcm[offset : offset + frame_bytes]
        if len(chunk) < frame_bytes:
            if not pad:
                return
            chunk += b"\x00" * (frame_bytes - len(chunk))
        yield chunk


def rms_dbfs(pcm: bytes) -> float:
    """Loudness of a PCM buffer, for logging and silence detection."""
    if len(pcm) < 2:
        return -120.0
    samples = struct.unpack(f"<{len(pcm) // 2}h", pcm[: len(pcm) // 2 * 2])
    if not samples:
        return -120.0
    mean_square = sum(s * s for s in samples) / len(samples)
    if mean_square <= 0:
        return -120.0
    return 10.0 * math.log10(mean_square / (32768.0**2))
