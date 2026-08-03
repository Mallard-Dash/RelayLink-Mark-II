#!/usr/bin/env python3
from pathlib import Path
import shutil
import time

path = Path("/opt/rackpanel/rackpanel.py")
backup = path.with_name(f"rackpanel.py.before-runtime-leds-{int(time.time())}.bak")

if not path.is_file():
    raise SystemExit(f"Missing file: {path}")

shutil.copy2(path, backup)
text = path.read_text()

old = "        self.leds: list[Any] = []\n"
new = (
    "        self.leds: list[Any] = []\n"
    "        self.led_by_role: dict[str, Any] = {}\n"
    "        self.activity_until = 0.0\n"
)
if old not in text:
    raise SystemExit("Could not find LED state anchor. No changes made.")
text = text.replace(old, new, 1)

start_marker = "    def _setup_leds(self) -> None:\n"
end_marker = "    def _blink_leds("
if start_marker not in text or end_marker not in text:
    raise SystemExit("Could not find LED methods. No changes made.")

start = text.index(start_marker)
end = text.index(end_marker, start)

replacement = '''    def _setup_leds(self) -> None:
        self.leds = []
        self.led_by_role = {}
        if LED is None:
            return

        roles = (
            "power", "link", "activity", "warning",
            "cpu", "ram", "disk", "rack"
        )
        configured = self.config.get("led_map")

        if isinstance(configured, dict):
            mapping = configured
        else:
            pins = self.config.get("led_gpios", [])
            mapping = dict(zip(roles, pins))

        for role, raw_pin in mapping.items():
            try:
                led = LED(int(raw_pin), initial_value=False)
                self.leds.append(led)
                self.led_by_role[str(role).lower()] = led
                print(f"LED {role}: GPIO{raw_pin} ready", flush=True)
            except Exception as exc:
                print(
                    f"LED {role} on GPIO {raw_pin} failed: {exc}",
                    flush=True,
                )

    def _set_led(self, role: str, state: bool) -> None:
        led = self.led_by_role.get(role)
        if led is not None:
            led.on() if state else led.off()

    def _all_leds(self, state: bool) -> None:
        for led in self.leds:
            led.on() if state else led.off()

    def _update_runtime_leds(self, local: dict[str, Any]) -> None:
        now = time.monotonic()
        slow_blink = int(now * 2) % 2 == 0
        fast_blink = int(now * 5) % 2 == 0

        # POWER: panelprogrammet kör.
        self._set_led("power", True)

        # LINK: fast sken med Prometheus, blink under anslutning.
        link = self.prometheus_ok or (
            not self.prometheus_checked and slow_blink
        )
        self._set_led("link", link)

        # ACTIVITY: kort puls efter lyckad Prometheus-hämtning.
        self._set_led("activity", now < self.activity_until)

        # WARNING: blink för okvitterat larm, fast sken efter kvittering.
        unacked = len(
            self.warnings.active(include_acknowledged=False)
        )
        active = len(
            self.warnings.active(include_acknowledged=True)
        )
        self._set_led(
            "warning",
            fast_blink if unacked else active > 0,
        )

        # Lokala resurslampor.
        cpu = float(local.get("cpu") or 0.0)
        ram = float(local.get("ram") or 0.0)
        disk = float(local.get("disk") or 0.0)

        self._set_led(
            "cpu",
            fast_blink if cpu >= 90 else cpu >= 35,
        )
        self._set_led(
            "ram",
            fast_blink if ram >= 90 else ram >= 65,
        )
        self._set_led(
            "disk",
            fast_blink if disk >= 90 else disk >= 75,
        )

        # RACK: fast när alla noder är online, blink vid degradering.
        if not self.remote:
            rack = slow_blink if self.prometheus_ok else False
        else:
            online = sum(
                1
                for node in self.remote.values()
                if node.get("online")
            )
            rack = (
                True
                if online == len(self.remote)
                else slow_blink if online else False
            )

        self._set_led("rack", rack)

'''
text = text[:start] + replacement + text[end:]

old = '''            self.prometheus_ok = True
            self.prometheus_checked = True
            self.last_prometheus_error = ""
'''
new = '''            self.prometheus_ok = True
            self.prometheus_checked = True
            self.last_prometheus_error = ""
            self.activity_until = time.monotonic() + 0.35
'''
if old not in text:
    raise SystemExit(
        "Could not find Prometheus success anchor. "
        f"Backup remains at {backup}"
    )
text = text.replace(old, new, 1)

old = '''                local = self.local_stats()
                self.update_warnings(local)
                image = self.render(local)
'''
new = '''                local = self.local_stats()
                self.update_warnings(local)
                self._update_runtime_leds(local)
                image = self.render(local)
'''
if old not in text:
    raise SystemExit(
        "Could not find main loop anchor. "
        f"Backup remains at {backup}"
    )
text = text.replace(old, new, 1)

path.write_text(text)
print(f"Patched: {path}")
print(f"Backup:  {backup}")
