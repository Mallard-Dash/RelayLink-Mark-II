from __future__ import annotations

import json
import stat
import tempfile
import unittest
from pathlib import Path

from relaylink_settings import SettingsStore, UserPreferences, normalize_theme

try:
    from relaylink_panel import RackPanel, palette_for
    HAS_RUNTIME_DEPS = True
except ModuleNotFoundError:
    RackPanel = palette_for = None
    HAS_RUNTIME_DEPS = False


class SettingsStoreTests(unittest.TestCase):
    def test_defaults_validation_and_atomic_persistence(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "settings.json"
            store = SettingsStore(path)
            self.assertEqual(
                store.load(sound_enabled=True, theme="relaylink"),
                UserPreferences(True, "relaylink"),
            )
            store.save(UserPreferences(False, "gruvbox"))
            self.assertEqual(
                store.load(sound_enabled=True, theme="relaylink"),
                UserPreferences(False, "gruvbox"),
            )
            self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o600)
            self.assertEqual(
                json.loads(path.read_text()),
                {"sound_enabled": False, "theme": "gruvbox"},
            )

    def test_unknown_theme_falls_back_safely(self) -> None:
        self.assertEqual(normalize_theme("GruvBox"), "gruvbox")
        self.assertEqual(normalize_theme("unknown"), "relaylink")


@unittest.skipUnless(HAS_RUNTIME_DEPS, "Pillow and psutil are runtime dependencies")
class SettingsMenuTests(unittest.TestCase):
    def panel_config(self, directory: str) -> dict:
        config = json.loads(Path("config.example.json").read_text())
        config["warning_db"] = str(Path(directory) / "warnings.sqlite3")
        config["settings_file"] = str(Path(directory) / "settings.json")
        config["encoder_debounce_seconds"] = 0.0
        return config

    def test_sound_and_theme_choices_survive_restart(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            panel = RackPanel(self.panel_config(directory), preview=True)
            self.addCleanup(panel.warnings.close)
            panel._toggle_sound()
            panel._toggle_theme()
            self.assertFalse(panel.sound_enabled)
            self.assertEqual(panel.theme_name, "gruvbox")
            self.assertEqual(panel.palette.bg, "#1d2021")

            restored = RackPanel(self.panel_config(directory), preview=True)
            self.addCleanup(restored.warnings.close)
            self.assertFalse(restored.sound_enabled)
            self.assertEqual(restored.theme_name, "gruvbox")
            self.assertEqual(restored.render({}).size, (128, 160))

    def test_encoder_navigates_and_activates_settings(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            panel = RackPanel(self.panel_config(directory), preview=True)
            self.addCleanup(panel.warnings.close)
            panel.page = panel.SETTINGS_PAGE
            panel.settings_selection = 0
            panel._encoder_released()
            self.assertFalse(panel.sound_enabled)
            panel._encoder_turn(1)
            self.assertEqual(panel.SETTINGS_ITEMS[panel.settings_selection], "THEME")
            panel._encoder_released()
            self.assertEqual(panel.theme_name, "gruvbox")
            panel._encoder_turn(1)
            self.assertEqual(panel.SETTINGS_ITEMS[panel.settings_selection], "EXIT")
            panel._encoder_released()
            self.assertEqual(panel.page, 0)

    def test_gruvbox_palette_uses_canonical_dark_colors(self) -> None:
        palette = palette_for("gruvbox")
        self.assertEqual(palette.bg, "#1d2021")
        self.assertEqual(palette.text, "#ebdbb2")
        self.assertEqual(palette.warning, "#fabd2f")
        self.assertEqual(palette.critical, "#fb4934")


if __name__ == "__main__":
    unittest.main()
