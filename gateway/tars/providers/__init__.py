"""Provider registry.

Adding a backend means adding a branch here and a module next to it.
"""

from __future__ import annotations

from ..config import ConfigError, ProviderConfig
from .base import ASRProvider, LLMProvider, ProviderUnavailable, TTSProvider


def build_asr(cfg: ProviderConfig) -> ASRProvider:
    if cfg.provider == "openai_compatible":
        from .asr_openai import OpenAICompatibleASR

        return OpenAICompatibleASR(
            base_url=cfg.require("base_url"),
            model=cfg.require("model"),
            api_key=cfg.get("api_key"),
            language=cfg.get("language"),
            timeout=float(cfg.get("timeout", 30.0)),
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
        )
    raise ConfigError(f"unknown tts provider: {cfg.provider}")


__all__ = [
    "ASRProvider",
    "LLMProvider",
    "TTSProvider",
    "ProviderUnavailable",
    "build_asr",
    "build_llm",
    "build_tts",
]
