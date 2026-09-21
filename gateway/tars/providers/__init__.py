"""Provider registry.

Adding a backend means adding a branch here and a module next to it.
"""

from __future__ import annotations

from ..config import ConfigError, ProviderConfig
from .base import (
    ASRProvider,
    LLMProvider,
    ProviderUnavailable,
    ToolCall,
    Transcript,
    TTSProvider,
)


def build_asr(cfg: ProviderConfig) -> ASRProvider:
    if cfg.provider == "openai_compatible":
        from .asr_openai import OpenAICompatibleASR

        return OpenAICompatibleASR(
            base_url=cfg.require("base_url"),
            model=cfg.require("model"),
            api_key=cfg.get("api_key"),
            language=cfg.get("language"),
            timeout=float(cfg.get("timeout", 30.0)),
            prompt=cfg.get("prompt"),
        )
    if cfg.provider == "faster_whisper":
        from .asr_faster_whisper import FasterWhisperASR

        return FasterWhisperASR(
            model=cfg.get("model", "small.en"),
            device=cfg.get("device", "cpu"),
            compute_type=cfg.get("compute_type", "int8"),
            language=cfg.get("language", "en"),
            beam_size=int(cfg.get("beam_size", 5)),
            vad_filter=bool(cfg.get("vad_filter", True)),
            download_root=cfg.get("download_root"),
        )
    raise ConfigError(f"unknown asr provider: {cfg.provider}")


def build_llm(cfg: ProviderConfig) -> LLMProvider:
    if cfg.provider == "openai_compatible":
        from .llm_openai import OpenAICompatibleLLM

        return OpenAICompatibleLLM(
            base_url=cfg.require("base_url"),
            model=cfg.require("model"),
            api_key=cfg.get("api_key"),
            temperature=float(cfg.get("temperature", 0.8)),
            max_tokens=int(cfg.get("max_tokens", 400)),
            timeout=float(cfg.get("timeout", 60.0)),
            extra_params=cfg.get("extra_params"),
        )
    raise ConfigError(f"unknown llm provider: {cfg.provider}")


def build_tts(cfg: ProviderConfig) -> TTSProvider:
    if cfg.provider == "edge":
        from .tts_edge import EdgeTTS

        return EdgeTTS(
            voice=cfg.get("voice", "en-US-AndrewNeural"),
            rate=cfg.get("rate", "+0%"),
            volume=cfg.get("volume", "+0%"),
            pitch=cfg.get("pitch", "+0Hz"),
            voices=cfg.get("voices"),
        )
    if cfg.provider == "piper":
        from .tts_piper import PiperTTS

        return PiperTTS(
            voice=cfg.get("voice", "en_US-ryan-medium"),
            voice_dir=cfg.get("voice_dir"),
            length_scale=cfg.get("length_scale"),
            noise_scale=cfg.get("noise_scale"),
            noise_w_scale=cfg.get("noise_w_scale"),
            voices=cfg.get("voices"),
        )
    raise ConfigError(f"unknown tts provider: {cfg.provider}")


__all__ = [
    "ASRProvider",
    "Transcript",
    "LLMProvider",
    "TTSProvider",
    "ToolCall",
    "ProviderUnavailable",
    "build_asr",
    "build_llm",
    "build_tts",
]
