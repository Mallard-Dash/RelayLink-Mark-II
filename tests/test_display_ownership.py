import json
import unittest
from pathlib import Path


class DisplayOwnershipTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.config = json.loads(Path("loki-rackpanel/config.json").read_text())
        cls.service = Path("loki-rackpanel/rackpanel.service").read_text()
        cls.takeover = Path("system/relaylink-display-takeover.sh").read_text()
        cls.setup = Path("system/relaylink-system-setup.sh").read_text()

    def test_service_is_unprivileged_and_conflicts_with_tty1(self) -> None:
        self.assertIn("User=relaylink", self.service)
        self.assertIn("Conflicts=getty@tty1.service", self.service)
        self.assertIn("ExecStartPre=+", self.service)
        self.assertNotIn("User=root", self.service)

    def test_fbcon_is_detached_before_app_owns_tft(self) -> None:
        self.assertIn("/sys/class/vtconsole/vtcon", self.takeover)
        self.assertIn('echo 0 > "$console/bind"', self.takeover)
        self.assertIn("another process owns", self.takeover)
        self.assertEqual(self.config["display_lock"], "/run/relaylink/display.lock")

    def test_boot_console_cleanup_is_backed_up_and_reversible(self) -> None:
        self.assertIn("boot-cmdline.txt", self.setup)
        self.assertIn('token != "console=tty1"', self.setup)
        self.assertIn("rollback_console", self.setup)
        self.assertIn("systemctl mask --force getty@tty1.service", self.setup)

    def test_terminal_and_hdmi_are_optional_backends(self) -> None:
        self.assertEqual(self.config["terminal_user"], "relaylink")
        self.assertGreaterEqual(self.config["terminal_font_size"], 8)
        self.assertEqual(self.config["hdmi_framebuffers"], "auto")
        self.assertGreater(self.config["hdmi_scan_seconds"], 0)


if __name__ == "__main__":
    unittest.main()
