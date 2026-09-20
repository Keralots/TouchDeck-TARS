"""Minimal ctypes binding to libopus.

The published Python wrappers are unmaintained and break on new interpreters;
we only need four entry points, so we bind them directly.

Requires the shared library: ``apt install libopus0`` on Debian/Ubuntu. Loading
is deferred to first use so that importing this module -- which the pure-logic
tests and the dev tooling do -- works on machines without it.
"""

from __future__ import annotations

import ctypes
import ctypes.util
import threading
from typing import Final

APPLICATION_VOIP: Final = 2048
APPLICATION_AUDIO: Final = 2049
APPLICATION_RESTRICTED_LOWDELAY: Final = 2051

_SET_BITRATE_REQUEST: Final = 4002
_SET_SIGNAL_REQUEST: Final = 4024
_SIGNAL_VOICE: Final = 3001

# 120 ms of 48 kHz is the worst case a single packet can decode to.
_MAX_DECODE_SAMPLES: Final = 5760
_MAX_PACKET_BYTES: Final = 4000

_lib: ctypes.CDLL | None = None
_lock = threading.Lock()


class OpusError(Exception):
    pass


def _open_library() -> ctypes.CDLL:
    candidates = [
        ctypes.util.find_library("opus"),
        "libopus.so.0",
        "libopus.so",
        "libopus.0.dylib",
        "opus.dll",
        "libopus-0.dll",
    ]
    for name in candidates:
        if not name:
            continue
        try:
            return ctypes.CDLL(name)
        except OSError:
            continue
    raise OpusError(
        "libopus not found; install it (Debian/Ubuntu: apt install libopus0)"
    )


def _declare(lib: ctypes.CDLL) -> ctypes.CDLL:
    lib.opus_encoder_create.restype = ctypes.c_void_p
    lib.opus_encoder_create.argtypes = [
        ctypes.c_int32, ctypes.c_int, ctypes.c_int, ctypes.POINTER(ctypes.c_int)
    ]
    lib.opus_encode.restype = ctypes.c_int32
    lib.opus_encode.argtypes = [
        ctypes.c_void_p, ctypes.POINTER(ctypes.c_int16), ctypes.c_int,
        ctypes.POINTER(ctypes.c_ubyte), ctypes.c_int32,
    ]
    lib.opus_encoder_destroy.argtypes = [ctypes.c_void_p]
    lib.opus_encoder_ctl.restype = ctypes.c_int

    lib.opus_decoder_create.restype = ctypes.c_void_p
    lib.opus_decoder_create.argtypes = [
        ctypes.c_int32, ctypes.c_int, ctypes.POINTER(ctypes.c_int)
    ]
    lib.opus_decode.restype = ctypes.c_int
    lib.opus_decode.argtypes = [
        ctypes.c_void_p, ctypes.POINTER(ctypes.c_ubyte), ctypes.c_int32,
        ctypes.POINTER(ctypes.c_int16), ctypes.c_int, ctypes.c_int,
    ]
    lib.opus_decoder_destroy.argtypes = [ctypes.c_void_p]

    lib.opus_strerror.restype = ctypes.c_char_p
    lib.opus_strerror.argtypes = [ctypes.c_int]
    return lib


def library() -> ctypes.CDLL:
    global _lib
    if _lib is None:
        with _lock:
            if _lib is None:
                _lib = _declare(_open_library())
    return _lib


def _strerror(code: int) -> str:
    return library().opus_strerror(code).decode("utf-8", "replace")


class Encoder:
    """PCM s16le mono -> Opus packets."""

    def __init__(
        self,
        sample_rate: int,
        channels: int = 1,
        application: int = APPLICATION_VOIP,
        bitrate: int = 24000,
    ) -> None:
        lib = library()
        error = ctypes.c_int()
        handle = lib.opus_encoder_create(
            sample_rate, channels, application, ctypes.byref(error)
        )
        if error.value != 0 or not handle:
            raise OpusError(f"opus_encoder_create: {_strerror(error.value)}")
        self._handle = handle
        self.sample_rate = sample_rate
        self.channels = channels
        self._ctl(_SET_BITRATE_REQUEST, bitrate)
        self._ctl(_SET_SIGNAL_REQUEST, _SIGNAL_VOICE)

    def _ctl(self, request: int, value: int) -> None:
        code = library().opus_encoder_ctl(
            ctypes.c_void_p(self._handle), ctypes.c_int(request), ctypes.c_int32(value)
        )
        if code < 0:
            raise OpusError(f"opus_encoder_ctl({request}): {_strerror(code)}")

    def encode(self, pcm: bytes) -> bytes:
        """Encode exactly one frame. ``pcm`` must hold a whole Opus frame."""
        frame_samples = len(pcm) // (2 * self.channels)
        buffer = (ctypes.c_ubyte * _MAX_PACKET_BYTES)()
        written = library().opus_encode(
            ctypes.c_void_p(self._handle),
            ctypes.cast(pcm, ctypes.POINTER(ctypes.c_int16)),
            frame_samples,
            buffer,
            _MAX_PACKET_BYTES,
        )
        if written < 0:
            raise OpusError(f"opus_encode: {_strerror(written)}")
        return bytes(buffer[:written])

    def close(self) -> None:
        if getattr(self, "_handle", None):
            library().opus_encoder_destroy(ctypes.c_void_p(self._handle))
            self._handle = None

    def __del__(self) -> None:
        try:
            self.close()
        except Exception:
            pass


class Decoder:
    """Opus packets -> PCM s16le mono."""

    def __init__(self, sample_rate: int, channels: int = 1) -> None:
        lib = library()
        error = ctypes.c_int()
        handle = lib.opus_decoder_create(sample_rate, channels, ctypes.byref(error))
        if error.value != 0 or not handle:
            raise OpusError(f"opus_decoder_create: {_strerror(error.value)}")
        self._handle = handle
        self.sample_rate = sample_rate
        self.channels = channels

    def decode(self, packet: bytes) -> bytes:
        buffer = (ctypes.c_int16 * (_MAX_DECODE_SAMPLES * self.channels))()
        samples = library().opus_decode(
            ctypes.c_void_p(self._handle),
            ctypes.cast(packet, ctypes.POINTER(ctypes.c_ubyte)),
            len(packet),
            buffer,
            _MAX_DECODE_SAMPLES,
            0,
        )
        if samples < 0:
            raise OpusError(f"opus_decode: {_strerror(samples)}")
        return bytes(buffer)[: samples * self.channels * 2]

    def close(self) -> None:
        if getattr(self, "_handle", None):
            library().opus_decoder_destroy(ctypes.c_void_p(self._handle))
            self._handle = None

    def __del__(self) -> None:
        try:
            self.close()
        except Exception:
            pass
