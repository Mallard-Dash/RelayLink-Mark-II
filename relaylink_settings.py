#!/usr/bin/env python3
"""Persistent user-facing settings for RelayLink Mark II."""
from __future__ import annotations

import json
import os
import threading
from dataclasses import dataclass
from pathlib import Path
from typing import Any


THEMES = ("relaylink", "gruvbox")


def normalize_theme(value: Any, default: str = "relaylink") -> str:
    theme = str(value).strip().lower()
    return theme if theme in THEMES else default


@dataclass(frozen=True)
class UserPreferences:
    sound_enabled: bool
    theme: str


class SettingsStore:
    """Load and atomically save the settings changed from the TFT menu."""

    def __init__(self, path: Path) -> None:
        self.path = path
        self.lock = threading.RLock()

    def load(self, *, sound_enabled: bool, theme: str) -> UserPreferences:
        defaults = UserPreferences(bool(sound_enabled), normalize_theme(theme))
        with self.lock:
            try:
                payload = json.loads(self.path.read_text())
            except FileNotFoundError:
                return defaults
            except (OSError, json.JSONDecodeError) as exc:
                print(f"SETTINGS: Could not read {self.path}: {exc}", flush=True)
                return defaults
        if not isinstance(payload, dict):
            return defaults
        stored_sound = payload.get("sound_enabled", defaults.sound_enabled)
        return UserPreferences(
            stored_sound if isinstance(stored_sound, bool) else defaults.sound_enabled,
            normalize_theme(payload.get("theme", defaults.theme), defaults.theme),
        )

    def save(self, preferences: UserPreferences) -> None:
        payload = {
            "sound_enabled": bool(preferences.sound_enabled),
            "theme": normalize_theme(preferences.theme),
        }
        encoded = json.dumps(payload, indent=2) + "\n"
        temporary = self.path.with_name(f".{self.path.name}.{os.getpid()}.tmp")
        with self.lock:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            try:
                descriptor = os.open(
                    temporary,
                    os.O_WRONLY | os.O_CREAT | os.O_TRUNC,
                    0o600,
                )
                with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
                    handle.write(encoded)
                    handle.flush()
                    os.fsync(handle.fileno())
                os.replace(temporary, self.path)
                os.chmod(self.path, 0o600)
            finally:
                try:
                    temporary.unlink()
                except FileNotFoundError:
                    pass
