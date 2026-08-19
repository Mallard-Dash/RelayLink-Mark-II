from __future__ import annotations

import json
import tempfile
import threading
import time
import unittest
from pathlib import Path

from relaylink_core import LedPattern, WarningCondition
from relaylink_sound import SOUND_SEQUENCES, SoundController

try:
    from relaylink_panel import RackPanel
    HAS_RUNTIME_DEPS = True
except ModuleNotFoundError:
    RackPanel = None
    HAS_RUNTIME_DEPS = False


class FakeToneOutput:
    def __init__(self) -> None:
        self.events: list[tuple[str, float | None]] = []
        self.lock = threading.Lock()

    def play(self, frequency: float) -> None:
        with self.lock:
            self.events.append(("play", frequency))

    def stop(self) -> None:
        with self.lock:
            self.events.append(("stop", None))

    def close(self) -> None:
        with self.lock:
            self.events.append(("close", None))

    def frequencies(self) -> list[int]:
        with self.lock:
            return [round(value) for event, value in self.events if event == "play" and value]


def encoded(name: str) -> list[tuple[int | None, int]]:
    return [
        (step.frequency_hz, round(step.duration_seconds * 1000))
        for step in SOUND_SEQUENCES[name]
    ]


class SoundSequenceTests(unittest.TestCase):
    def test_sequences_match_the_relaylink_sound_language(self) -> None:
        self.assertEqual(
            encoded("startup"),
            [(330, 70), (None, 45), (990, 45), (None, 90), (660, 110), (None, 35), (1320, 55)],
        )
        self.assertEqual(
            encoded("warning"),
            [(740, 180), (520, 180), (740, 180), (520, 180), (None, 600)],
        )
        self.assertEqual(
            encoded("usb_in"),
            [(1200, 35), (None, 30), (1200, 35), (None, 30), (800, 55)],
        )
        self.assertEqual(
            encoded("usb_out"),
            [(800, 55), (None, 30), (1200, 35), (None, 30), (1200, 35)],
        )
        self.assertEqual(
            encoded("reboot"),
            [(900, 60), (450, 130), (None, 180), (450, 40), (900, 40)],
        )
        self.assertLess(sum(step.duration_seconds for step in SOUND_SEQUENCES["startup"]), 0.5)

    def test_one_shot_calls_are_non_blocking_and_serialized(self) -> None:
        output = FakeToneOutput()
        controller = SoundController(output, duration_scale=0.01)
        self.addCleanup(controller.close)
        started = time.monotonic()
        self.assertTrue(controller.sound_startup())
        self.assertLess(time.monotonic() - started, 0.02)
        self.assertTrue(controller.wait_idle(0.5))
        self.assertEqual(output.frequencies(), [330, 990, 660, 1320])

        output.events.clear()
        controller.sound_usb_in()
        controller.sound_usb_out()
        self.assertTrue(controller.wait_idle(0.5))
        self.assertEqual(output.frequencies(), [1200, 1200, 800, 800, 1200, 1200])

    def test_warning_repeats_until_stopped(self) -> None:
        output = FakeToneOutput()
        controller = SoundController(output, duration_scale=0.01)
        self.addCleanup(controller.close)
        controller.sound_warning_start()
        deadline = time.monotonic() + 0.5
        while len(output.frequencies()) < 6 and time.monotonic() < deadline:
            time.sleep(0.002)
        self.assertGreaterEqual(len(output.frequencies()), 6)
        self.assertTrue(controller.warning_active)

        controller.sound_warning_stop()
        self.assertTrue(controller.wait_idle(0.5))
        played = len(output.frequencies())
        time.sleep(0.03)
        self.assertEqual(len(output.frequencies()), played)
        self.assertFalse(controller.warning_active)

    def test_muting_stops_active_audio_and_blocks_new_events(self) -> None:
        output = FakeToneOutput()
        controller = SoundController(output, duration_scale=0.1)
        self.addCleanup(controller.close)
        controller.sound_warning_start()
        deadline = time.monotonic() + 0.5
        while not output.frequencies() and time.monotonic() < deadline:
            time.sleep(0.002)
        controller.set_enabled(False)
        self.assertTrue(controller.wait_idle(0.5))
        played = len(output.frequencies())
        self.assertFalse(controller.sound_usb_in())
        time.sleep(0.03)
        self.assertEqual(len(output.frequencies()), played)
        self.assertFalse(controller.enabled)
        controller.set_enabled(True)
        self.assertTrue(controller.sound_usb_in())
        self.assertTrue(controller.wait_idle(0.5))
        self.assertTrue(controller.enabled)

    def test_reboot_replaces_pending_audio(self) -> None:
        output = FakeToneOutput()
        controller = SoundController(output, duration_scale=0.01)
        self.addCleanup(controller.close)
        controller.sound_warning_start()
        controller.sound_usb_in()
        controller.sound_reboot()
        self.assertTrue(controller.wait_idle(0.5))
        self.assertEqual(output.frequencies()[-4:], [900, 450, 450, 900])
        self.assertFalse(controller.warning_active)


@unittest.skipUnless(HAS_RUNTIME_DEPS, "Pillow and psutil are runtime dependencies")
class SoundIntegrationTests(unittest.TestCase):
    def test_acknowledgement_stops_sound_and_warning_led(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            config = json.loads(Path("config.example.json").read_text())
            config["warning_db"] = str(Path(directory) / "warnings.sqlite3")
            panel = RackPanel(config, preview=True)
            self.addCleanup(panel.warnings.close)

            class FakeSound:
                stopped = False

                def sound_warning_stop(self) -> None:
                    self.stopped = True

            panel.sound = FakeSound()
            panel.warnings.sync([
                WarningCondition(
                    "test",
                    "TEST WARNING",
                    led_patterns={"warn": LedPattern.BLINK},
                )
            ])
            panel.acknowledge_warnings()
            self.assertTrue(panel.sound.stopped)
            self.assertTrue(panel.warnings.active()[0]["acknowledged"])
            panel._runtime_leds()
            self.assertEqual(panel.led_controller.current_patterns()["warn"], LedPattern.OFF)

    def test_usb_scanner_tracks_physical_devices_only(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            device = root / "1-2"
            interface = root / "1-2:1.0"
            device.mkdir()
            interface.mkdir()
            (device / "idVendor").write_text("1234\n")
            (device / "idProduct").write_text("abcd\n")
            (device / "serial").write_text("unit-1\n")
            self.assertEqual(
                RackPanel._usb_device_ids(root),
                {"1-2:1234:abcd:unit-1"},
            )


if __name__ == "__main__":
    unittest.main()
