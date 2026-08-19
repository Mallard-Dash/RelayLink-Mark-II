import json
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]


class PublicRepositoryTests(unittest.TestCase):
    def test_example_configuration_contains_no_local_secret(self) -> None:
        config = json.loads((ROOT / "config.example.json").read_text())
        self.assertEqual(config["control_api"]["token"], "")
        self.assertEqual(config["control_api"]["host"], "127.0.0.1")
        self.assertEqual(config["prometheus_url"], "http://127.0.0.1:9090")

    def test_legacy_entry_points_are_absent(self) -> None:
        obsolete = (
            "rackpanel-v2",
            "loki-rackpanel",
            "rackpanel_v3_acknowledged_alerts.py",
            "relaylink_api.py",
            "one_start_fix.sh",
        )
        for relative in obsolete:
            self.assertFalse((ROOT / relative).exists(), relative)

    def test_local_runtime_files_are_ignored(self) -> None:
        ignore = (ROOT / ".gitignore").read_text()
        for pattern in ("__pycache__/", "*.py[cod]", "config.json", ".env", "*.key", "*.db", "*.log", "Media/"):
            self.assertIn(pattern, ignore)

    def test_english_public_documents(self) -> None:
        text = "\n".join(
            (ROOT / relative).read_text()
            for relative in (
                "README.md",
                "SECURITY.md",
                "relaylink-control/static/index.html",
                "relaylink-control/static/app.js",
            )
        )
        for character in "\u00e5\u00e4\u00f6\u00c5\u00c4\u00d6":
            self.assertNotIn(character, text)


if __name__ == "__main__":
    unittest.main()
