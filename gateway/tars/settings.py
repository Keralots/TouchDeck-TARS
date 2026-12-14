"""Settings saved from the web panel, layered over config.yaml.

config.yaml stays the user's file and the panel never rewrites it (PyYAML would
drop its comments, and Docker mounts it read-only). What the panel saves lives
in data/settings.json and wins over config.yaml on every start; clearing a
section returns it to config.yaml.
"""

from __future__ import annotations

import json
import logging
import os
from pathlib import Path
from typing import Any

from .config import Config
from .persona import Persona

log = logging.getLogger(__name__)

SECTIONS = ("persona", "memory_aliases", "home_assistant")
PERSONA_KEYS = ("style", "humor", "honesty", "language")
LANGUAGES = ("auto", "en", "pl")


class Settings:
    def __init__(self, path: str | Path) -> None:
        self.path = Path(path)
        self._data: dict[str, Any] = {}
        if self.path.exists():
            try:
                loaded = json.loads(self.path.read_text(encoding="utf-8"))
                if isinstance(loaded, dict):
                    self._data = {k: v for k, v in loaded.items() if k in SECTIONS}
            except (OSError, ValueError) as exc:
                # A broken file must not stop TARS from starting on config.yaml.
                log.error("ignoring unreadable %s: %s", self.path, exc)

    def get(self, section: str) -> Any:
        return self._data.get(section)

    def set(self, section: str, value: Any) -> None:
        if section not in SECTIONS:
            raise KeyError(section)
        self._data[section] = value
        self._write()

    def clear(self, section: str) -> None:
        if self._data.pop(section, None) is not None:
            self._write()

    def _write(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(
            json.dumps(self._data, ensure_ascii=False, indent=2), encoding="utf-8"
        )
        os.replace(tmp, self.path)


def home_token(config_block: dict[str, Any]) -> str | None:
    """The HA token: config.yaml's if it has one, else HA_TOKEN. Never saved."""
    return config_block.get("token") or os.environ.get("HA_TOKEN") or None


def effective_home(config_block: dict[str, Any], saved: dict[str, Any] | None) -> dict[str, Any]:
    """The home_assistant block to build from: saved allowlist plus the token."""
    if saved is None:
        return config_block
    merged = {k: v for k, v in saved.items() if k != "token"}
    token = home_token(config_block)
    if token:
        merged["token"] = token
    return merged


def apply_startup(config: Config, settings: Settings) -> None:
    """Fold saved memory aliases and allowlist into the config before building."""
    aliases = settings.get("memory_aliases")
    if isinstance(aliases, dict):
        config.memory.aliases = {str(k): str(v) for k, v in aliases.items()}
    config.home_assistant = effective_home(
        config.home_assistant, settings.get("home_assistant")
    )


def apply_persona(persona: Persona, config: Config, values: dict[str, Any]) -> None:
    """Apply saved persona values the way a live switch does: style, then dials."""
    if "style" in values:
        persona.set_style(str(values["style"]))
    if "humor" in values:
        persona.set_humor(int(values["humor"]))
    if "honesty" in values:
        persona.set_honesty(int(values["honesty"]))
    if "language" in values:
        language = str(values["language"])
        if language not in LANGUAGES:
            raise ValueError(f"language must be one of {', '.join(LANGUAGES)}")
        # The session reads the config, the prompt reads the persona.
        persona.language = language
        config.persona.language = language
