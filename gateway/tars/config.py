"""Configuration loading.

Anything that looks like ``${VAR}`` is replaced from the environment, so
config.yaml can be committed-adjacent without carrying secrets.
"""

from __future__ import annotations

import os
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml

_ENV_REF = re.compile(r"\$\{([A-Za-z_][A-Za-z0-9_]*)\}")


class ConfigError(Exception):
    pass


def _expand(value: Any) -> Any:
    if isinstance(value, str):
        def sub(match: re.Match[str]) -> str:
            name = match.group(1)
            resolved = os.environ.get(name)
            if resolved is None:
                raise ConfigError(
                    f"config references ${{{name}}} but that variable is not set"
                )
            return resolved

        return _ENV_REF.sub(sub, value)
    if isinstance(value, dict):
        return {k: _expand(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_expand(v) for v in value]
    return value


@dataclass
class ServerConfig:
    host: str = "0.0.0.0"
    websocket_port: int = 8000
    http_port: int = 8003
    auth_token: str | None = None
    public_host: str = "127.0.0.1"


@dataclass
class AudioConfig:
    input_sample_rate: int = 16000
    output_sample_rate: int = 16000
    frame_duration_ms: int = 60
    max_utterance_seconds: int = 30

    @property
    def input_frame_samples(self) -> int:
        return self.input_sample_rate * self.frame_duration_ms // 1000

    @property
    def output_frame_samples(self) -> int:
        return self.output_sample_rate * self.frame_duration_ms // 1000


@dataclass
class PersonaConfig:
    name: str = "TARS"
    humor: int = 75
    honesty: int = 90
    language: str = "en"
    # "classic" is the original voice; "calm" is terser with humour nearly off.
    style: str = "classic"


@dataclass
class ProviderConfig:
    """Generic provider block. Extra keys stay in ``options``."""

    provider: str
    options: dict[str, Any] = field(default_factory=dict)

    def get(self, key: str, default: Any = None) -> Any:
        return self.options.get(key, default)

    def require(self, key: str) -> Any:
        if key not in self.options or self.options[key] in (None, ""):
            raise ConfigError(f"provider '{self.provider}' requires '{key}'")
        return self.options[key]

    @classmethod
    def parse(cls, raw: dict[str, Any], what: str) -> "ProviderConfig":
        options = dict(raw)
        provider = options.pop("provider", None)
        if not provider:
            raise ConfigError(f"{what}.provider is required")
        return cls(provider=provider, options=options)


@dataclass
class DeviceConfig:
    """Preferences asserted on the board over MCP on every connection."""

    volume: int | None = None
    theme: str | None = None
    brightness: int | None = None


@dataclass
class MemoryConfig:
    path: str = "data/tars.db"
    recent_turns: int = 12
    # Device-Id -> the Device-Id whose memory it shares, so a second terminal
    # carries on the same conversation. Matched case-insensitively.
    aliases: dict[str, str] = field(default_factory=dict)

    def memory_id(self, device_id: str) -> str:
        wanted = device_id.lower()
        for alias, target in self.aliases.items():
            if alias.lower() == wanted:
                return target
        return device_id


@dataclass
class Config:
    server: ServerConfig
    audio: AudioConfig
    persona: PersonaConfig
    asr: ProviderConfig
    llm: ProviderConfig
    tts: ProviderConfig
    memory: MemoryConfig
    device: DeviceConfig
    root: Path
    # Kept as the raw mapping: the allowlist is data, not settings, and every
    # shape of it is validated in one place by homeassistant.build().
    home_assistant: dict[str, Any] = field(default_factory=dict)
    # Which model decides *what to do*, as opposed to what to say.
    router: dict[str, Any] = field(default_factory=dict)

    @classmethod
    def load(cls, path: str | Path) -> "Config":
        path = Path(path).resolve()
        if not path.exists():
            raise ConfigError(f"no config at {path} (copy config.example.yaml)")
        raw = _expand(yaml.safe_load(path.read_text(encoding="utf-8")) or {})
        return cls(
            server=ServerConfig(**raw.get("server", {})),
            audio=AudioConfig(**raw.get("audio", {})),
            persona=PersonaConfig(**raw.get("persona", {})),
            asr=ProviderConfig.parse(raw.get("asr", {}), "asr"),
            llm=ProviderConfig.parse(raw.get("llm", {}), "llm"),
            tts=ProviderConfig.parse(raw.get("tts", {}), "tts"),
            memory=MemoryConfig(**raw.get("memory", {})),
            device=DeviceConfig(**raw.get("device", {})),
            root=path.parent,
            home_assistant=raw.get("home_assistant") or {},
            router=raw.get("router") or {},
        )

    def resolve(self, relative: str) -> Path:
        candidate = Path(relative)
        return candidate if candidate.is_absolute() else self.root / candidate
