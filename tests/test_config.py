import json
import unittest
from pathlib import Path


class MarkIIV2ConfigTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.config = json.loads(Path("loki-rackpanel/config.json").read_text())

    def test_gpio_plan_has_no_conflicts(self) -> None:
        display = {10, 11, 8, 25, 24, 18}
        encoder = set(self.config["encoder_gpios"].values())
        leds = set(self.config["led_gpios"].values())
        self.assertEqual(encoder, {17, 27, 22})
        self.assertEqual(leds, {26, 5, 6, 12, 13, 16})
        self.assertFalse(display & encoder)
        self.assertFalse(display & leds)
        self.assertFalse(encoder & leds)

    def test_rotation_long_press_and_startup_test(self) -> None:
        self.assertEqual(self.config["display_rotation"], 180)
        self.assertEqual(self.config["hold_seconds"], 3.0)
        self.assertEqual(self.config["startup_lamp_test_seconds"], 3.0)
        self.assertGreater(self.config["encoder_debounce_seconds"], 0)

    def test_temperature_hysteresis_is_valid(self) -> None:
        thresholds = self.config["thresholds"]
        self.assertLess(thresholds["pi_temp_reset"], thresholds["pi_temp_warning"])
        self.assertLess(thresholds["node_temp_reset"], thresholds["node_temp_warning"])
        self.assertLess(thresholds["pi_temp_warning"], thresholds["pi_temp_critical"])


if __name__ == "__main__":
    unittest.main()
