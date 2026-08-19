from __future__ import annotations

import io
import json
import tempfile
import time
import unittest
from pathlib import Path

try:
    from PIL import Image
    from relaylink_panel import Framebuffer, RackPanel, convert_i32
    HAS_RUNTIME_DEPS = True
except ModuleNotFoundError:
    Image = Framebuffer = RackPanel = convert_i32 = None
    HAS_RUNTIME_DEPS = False

from relaylink_core import (
    LEDController,
    LedPattern,
    WarningCondition,
    WarningStore,
    pattern_is_on,
    warning_led_patterns,
)
class FakeOutput:
    def __init__(self) -> None:
        self.value = False

    def on(self) -> None:
        self.value = True

    def off(self) -> None:
        self.value = False


class LedControllerTests(unittest.TestCase):
    def test_patterns_are_non_blocking_and_deterministic(self) -> None:
        self.assertTrue(pattern_is_on(LedPattern.SOLID, 123.0))
        self.assertFalse(pattern_is_on(LedPattern.OFF, 123.0))
        self.assertTrue(pattern_is_on(LedPattern.DOUBLE_BLINK, 0.05))
        self.assertFalse(pattern_is_on(LedPattern.DOUBLE_BLINK, 0.5))

    def test_highest_priority_warning_wins_without_pattern_or(self) -> None:
        warnings = [
            {"key": "low", "priority": 60, "led_patterns": {"link": "blink"}},
            {"key": "high", "priority": 10, "led_patterns": {"warn": "solid", "io": "fast_blink"}},
        ]
        result = warning_led_patterns(
            warnings,
            internet_online=True,
            io_active=False,
            fan_monitored=False,
            fan_ok=None,
        )
        self.assertEqual(result["warn"], LedPattern.SOLID)
        self.assertEqual(result["io"], LedPattern.FAST_BLINK)
        self.assertEqual(result["link"], LedPattern.SOLID)

    def test_led_test_returns_to_latest_real_status(self) -> None:
        now = [10.0]
        output = FakeOutput()
        controller = LEDController({"power": output}, clock=lambda: now[0])
        controller.set_normal({"power": LedPattern.SOLID})
        self.assertTrue(controller.start_test("power"))
        controller.update()
        self.assertTrue(output.value)
        now[0] += 5.0
        controller.update()
        self.assertTrue(output.value)
        self.assertFalse(controller.test_active)

    def test_startup_lamp_test_has_all_six_roles(self) -> None:
        now = [0.0]
        outputs = {name: FakeOutput() for name in ("power", "io", "link", "fan", "warn", "temp")}
        controller = LEDController(outputs, clock=lambda: now[0])
        controller.start_startup(3.0, 2.0)
        controller.update()
        self.assertTrue(all(output.value for output in outputs.values()))
        now[0] = 3.1
        patterns = controller.current_patterns()
        self.assertEqual(patterns["power"], LedPattern.BLINK)
        self.assertTrue(all(patterns[role] == LedPattern.OFF for role in outputs if role != "power"))


class WarningStoreTests(unittest.TestCase):
    def test_acknowledged_active_fault_remains_and_rearms(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            store = WarningStore(Path(directory) / "warnings.sqlite3", repeat_seconds=2)
            self.addCleanup(store.close)
            fault = WarningCondition("disk", "LOCAL DISK HIGH", "92% USED", priority=30)
            store.sync([fault])
            store.acknowledge_all()
            active = store.active()
            self.assertEqual(len(active), 1)
            self.assertTrue(active[0]["acknowledged"])
            store.db.execute(
                "UPDATE warnings SET acknowledged_at=? WHERE warning_key='disk'",
                (time.time() - 3,),
            )
            store.db.commit()
            store.sync([fault])
            self.assertFalse(store.active()[0]["acknowledged"])

    def test_acknowledge_removes_inactive_history_only(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            store = WarningStore(Path(directory) / "warnings.sqlite3")
            self.addCleanup(store.close)
            store.sync([WarningCondition("old", "OLD")])
            store.sync([])
            store.acknowledge_all()
            count = store.db.execute("SELECT count(*) FROM warnings").fetchone()[0]
            self.assertEqual(count, 0)


@unittest.skipUnless(HAS_RUNTIME_DEPS, "Pillow and psutil are runtime dependencies")
class DisplayAndInputTests(unittest.TestCase):
    def test_framebuffer_rotation_is_applied_to_whole_frame(self) -> None:
        framebuffer = Framebuffer.__new__(Framebuffer)
        framebuffer.rotation = 180
        framebuffer.role = "tft"
        framebuffer.width = 128
        framebuffer.height = 160
        framebuffer.bits_per_pixel = 16
        framebuffer.row_bytes = 128 * 2
        framebuffer.stride = framebuffer.row_bytes
        framebuffer.handle = io.BytesIO()
        image = Image.new("RGB", (128, 160), "black")
        image.putpixel((127, 159), (255, 0, 0))
        framebuffer.show(image)
        first_pixel = framebuffer.handle.getvalue()[:2]
        self.assertEqual(first_pixel, bytes((0x00, 0xF8)))

    def test_hdmi_scaling_preserves_aspect_with_black_margins(self) -> None:
        sink = Framebuffer.__new__(Framebuffer)
        sink.role = "hdmi"
        sink.rotation = 0
        sink.width = 640
        sink.height = 480
        logical = Image.new("RGB", (128, 160), "red")
        mirrored = sink._compose(logical)
        self.assertEqual(mirrored.size, (640, 480))
        self.assertEqual(mirrored.getpixel((0, 0)), (0, 0, 0))
        self.assertEqual(mirrored.getpixel((320, 240)), (255, 0, 0))

    def test_rotary_short_press_exits_terminal_without_ack(self) -> None:
        class FakeTerminal:
            closed = False
            def close(self) -> None:
                self.closed = True

        with tempfile.TemporaryDirectory() as directory:
            config = json.loads(Path("config.example.json").read_text())
            config["warning_db"] = str(Path(directory) / "warnings.sqlite3")
            panel = RackPanel(config, preview=True)
            self.addCleanup(panel.warnings.close)
            terminal = FakeTerminal()
            panel.terminal = terminal
            panel.display_mode = "terminal"
            panel._encoder_released()
            self.assertFalse(panel.terminal_mode)
            self.assertTrue(terminal.closed)
            self.assertEqual(panel.warnings.active(), [])

    def test_boot_splash_is_generated_without_external_asset(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            config = json.loads(Path("config.example.json").read_text())
            config["warning_db"] = str(Path(directory) / "warnings.sqlite3")
            panel = RackPanel(config, preview=True)
            self.addCleanup(panel.warnings.close)
            self.assertEqual(panel._boot_splash().size, (128, 160))
            self.assertNotIn("boot_logo", config)

    def test_i32_converter_matches_rust_binary_and_hex(self) -> None:
        self.assertEqual(
            convert_i32("42"),
            {"decimal": "42", "binary": "101010", "hexadecimal": "2a"},
        )
        self.assertEqual(convert_i32("-1")["binary"], "1" * 32)
        self.assertEqual(convert_i32("-1")["hexadecimal"], "ffffffff")
        with self.assertRaises(ValueError):
            convert_i32("2147483648")

    def test_converter_keyboard_entry_and_backspace(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            config = json.loads(Path("config.example.json").read_text())
            config["warning_db"] = str(Path(directory) / "warnings.sqlite3")
            panel = RackPanel(config, preview=True)
            self.addCleanup(panel.warnings.close)
            panel.page = panel.CONVERTER_PAGE
            for character in b"-15":
                panel._relaylink_key(bytes((character,)))
            panel._relaylink_key(b"\r")
            self.assertEqual(panel.converter_result["decimal"], "-15")
            self.assertEqual(panel.converter_result["hexadecimal"], "fffffff1")
            panel._relaylink_key(b"\x7f")
            self.assertEqual(panel.converter_input, "-1")
            self.assertIsNone(panel.converter_result)
            self.assertEqual(panel.render({}).size, (128, 160))

    def test_encoder_wrap_and_led_test_edge_exit(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            config = json.loads(Path("config.example.json").read_text())
            config["warning_db"] = str(Path(directory) / "warnings.sqlite3")
            config["settings_file"] = str(Path(directory) / "settings.json")
            config["encoder_debounce_seconds"] = 0.0
            panel = RackPanel(config, preview=True)
            self.addCleanup(panel.warnings.close)
            panel.page = 0
            panel._encoder_turn(-1)
            self.assertEqual(panel.page, panel.SETTINGS_PAGE)
            self.assertEqual(panel.SETTINGS_ITEMS[panel.settings_selection], "EXIT")
            panel._encoder_turn(1)
            self.assertEqual(panel.page, 0)
            panel.page = 4
            panel._encoder_turn(1)
            self.assertEqual(panel.page, panel.CONVERTER_PAGE)
            panel._encoder_turn(1)
            self.assertEqual(panel.page, panel.LED_TEST_PAGE)
            panel.led_test_selection = len(panel.LED_TEST_ITEMS) - 1
            panel._encoder_turn(1)
            self.assertEqual(panel.page, panel.SETTINGS_PAGE)


if __name__ == "__main__":
    unittest.main()
