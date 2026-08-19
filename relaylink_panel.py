#!/usr/bin/env python3
"""RelayLink Mark-II V2 display, monitoring and input controller."""
from __future__ import annotations

import argparse
import json
import math
import os
import signal
import socket
import subprocess
import sys
import threading
import time
import urllib.parse
import urllib.request
from array import array
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any

import psutil
from PIL import Image, ImageDraw, ImageFont

try:
    from gpiozero import Button, DigitalInputDevice, LED, RotaryEncoder
except Exception:
    Button = DigitalInputDevice = LED = RotaryEncoder = None

from relaylink_display import DisplayController, FramebufferSink
from relaylink_terminal import KeyboardInput, PTYTerminal
from relaylink_sound import SoundController
from relaylink_settings import SettingsStore, UserPreferences, normalize_theme

from relaylink_core import (
    LED_ROLES,
    LEDController,
    LedPattern,
    WarningCondition,
    WarningStore,
    warning_led_patterns,
)

try:
    from relaylink_control_api import ControlAPI
except ImportError:
    ControlAPI = None


WIDTH = 128
HEIGHT = 160


@dataclass
class Palette:
    bg: str = "#061014"
    panel: str = "#0b1d22"
    grid: str = "#17343b"
    text: str = "#d9f4ee"
    dim: str = "#73928e"
    accent: str = "#44f0b7"
    blue: str = "#42bff5"
    warning: str = "#ffb347"
    critical: str = "#ff5f5f"
    ok: str = "#62e36f"


def palette_for(theme: str) -> Palette:
    if normalize_theme(theme) == "gruvbox":
        return Palette(
            bg="#1d2021",
            panel="#282828",
            grid="#504945",
            text="#ebdbb2",
            dim="#928374",
            accent="#b8bb26",
            blue="#83a598",
            warning="#fabd2f",
            critical="#fb4934",
            ok="#b8bb26",
        )
    return Palette()


class PrometheusClient:
    def __init__(self, base_url: str, timeout: float = 2.5) -> None:
        self.url = base_url.rstrip("/") + "/api/v1/query"
        self.timeout = timeout

    def query(self, expression: str) -> list[dict[str, Any]]:
        params = urllib.parse.urlencode({"query": expression})
        request = urllib.request.Request(
            f"{self.url}?{params}",
            headers={"User-Agent": "RelayLink-Mark-II-V2/2.0"},
        )
        with urllib.request.urlopen(request, timeout=self.timeout) as response:
            payload = json.load(response)
        if payload.get("status") != "success":
            raise RuntimeError(payload.get("error", "Prometheus query failed"))
        return payload["data"]["result"]


Framebuffer = FramebufferSink


def convert_i32(text: str) -> dict[str, str]:
    """Match Rust i32 decimal parsing and lower binary/hex formatting."""
    normalized = text.strip()
    if not normalized:
        raise ValueError("input is empty")
    value = int(normalized, 10)
    if not -(2**31) <= value <= 2**31 - 1:
        raise ValueError("input is outside i32 range")
    encoded = value & 0xFFFFFFFF if value < 0 else value
    return {
        "decimal": str(value),
        "binary": format(encoded, "b"),
        "hexadecimal": format(encoded, "x"),
    }


class RackPanel:
    PAGE_NAMES = [
        "OVERVIEW",
        "RASPBERRY PI",
        "RACK NODES",
        "NETWORK",
        "WARNINGS",
        "CONVERTER",
        "LED TEST",
        "SETTINGS",
    ]
    LED_TEST_ITEMS = ["EXIT", "ALL", "PWR", "I/O", "LINK", "FAN", "WARN", "TEMP"]
    CONVERTER_PAGE = 5
    LED_TEST_PAGE = 6
    SETTINGS_PAGE = 7
    SETTINGS_ITEMS = ("SOUNDS", "THEME", "EXIT")

    def __init__(self, config: dict[str, Any], preview: bool = False) -> None:
        self.config = config
        self.preview = preview
        self.settings_store = SettingsStore(
            Path(str(config.get("settings_file", "/var/lib/rackpanel/settings.json")))
        )
        preferences = self.settings_store.load(
            sound_enabled=bool(config.get("sound_enabled", True)),
            theme=str(config.get("theme", "relaylink")),
        )
        self.sound_enabled = preferences.sound_enabled
        self.theme_name = preferences.theme
        self.config["sound_enabled"] = self.sound_enabled
        self.config["theme"] = self.theme_name
        self.palette = palette_for(self.theme_name)
        self.prom = PrometheusClient(
            str(config["prometheus_url"]),
            float(config.get("network_timeout_seconds", 2.5)),
        )
        self.warnings = WarningStore(
            Path(config["warning_db"]),
            float(config.get("warning_repeat_seconds", 300)),
        )
        self.page = 0
        self.page_lock = threading.RLock()
        self.mode_lock = threading.RLock()
        self.display_mode = "relaylink"
        self.terminal: PTYTerminal | None = None
        self.keyboard: KeyboardInput | None = None
        self.last_local: dict[str, Any] | None = None
        self.converter_input = ""
        self.converter_result: dict[str, str] | None = None
        self.converter_error = ""
        self.led_test_selection = 1
        self.settings_selection = 0
        self.settings_status = ""
        self.settings_status_until = 0.0
        self.long_hold = False
        self.last_encoder_event = 0.0
        self.remote: dict[str, dict[str, Any]] = {}
        self.prometheus_ok = False
        self.prometheus_checked = False
        self.last_prometheus_error = ""
        self.last_remote_update = 0.0
        self.stop_event = threading.Event()
        self.sound_ready = False
        self.previous_net = psutil.net_io_counters()
        self.previous_net_time = time.monotonic()
        self.net_rx_rate = 0.0
        self.net_tx_rate = 0.0
        self.internet_online = False
        self.internet_checked = False
        self.internet_latency_ms: float | None = None
        self.interface_name = "N/A"
        self.interface_up = False
        self.lan_online = False
        self.tailscale_connected = False
        self.tailscale_checked = False
        self.io_active_until = 0.0
        self.local_temp_alarm = False
        self.node_temp_alarms: dict[str, bool] = {}
        self.fan_monitored = False
        self.fan_ok: bool | None = None
        self.fan_rpm: float | None = None
        self.fan_sensor = None
        self.fan_pulses = 0
        self.fan_lock = threading.Lock()
        self.last_power_check = 0.0
        self.power_status: dict[str, Any] = {
            "available": False,
            "throttled": False,
            "raw": None,
        }
        self.ack_message_until = 0.0
        self.fonts = self._load_fonts()
        self.fb = None if preview else DisplayController(config)
        self.encoder = None
        self.encoder_button = None
        self.leds: list[Any] = []
        self.led_pairs: dict[str, list[Any]] = {role: [] for role in LED_ROLES}
        self.led_controller = LEDController({}, config.get("blink_rates", {}))
        self.sound = SoundController()
        self.control_api = None
        if not preview:
            self._setup_leds()
            self._setup_sound()
            self._setup_encoder()
            self._setup_fan_monitor()
            self.keyboard = KeyboardInput(
                self.enter_terminal_mode,
                lambda: self.terminal_mode,
                self._terminal_write,
                self._relaylink_key,
            )

    
    @property
    def terminal_mode(self) -> bool:
        with self.mode_lock:
            return self.display_mode == "terminal"

    def _terminal_write(self, data: bytes) -> None:
        with self.mode_lock:
            terminal = self.terminal
        if terminal is not None:
            terminal.write(data)

    def _relaylink_key(self, data: bytes) -> None:
        with self.page_lock:
            if self.page != self.CONVERTER_PAGE:
                return
            if data in (b"\r", b"\n"):
                try:
                    self.converter_result = convert_i32(self.converter_input)
                    self.converter_error = ""
                except (TypeError, ValueError):
                    self.converter_result = None
                    self.converter_error = "ENTER VALID I32"
                return
            if data in (b"\x7f", b"\b"):
                self.converter_input = self.converter_input[:-1]
                self.converter_result = None
                self.converter_error = ""
                return
            if len(data) != 1:
                return
            try:
                character = data.decode("ascii")
            except UnicodeDecodeError:
                return
            valid_sign = character in "+-" and not self.converter_input
            if (character.isdigit() or valid_sign) and len(self.converter_input) < 11:
                self.converter_input += character
                self.converter_result = None
                self.converter_error = ""

    def enter_terminal_mode(self) -> None:
        with self.mode_lock:
            if self.display_mode == "terminal":
                return
            try:
                terminal = PTYTerminal(self.config)
                terminal.start()
            except Exception as exc:
                print(f"DISPLAY: Terminal mode unavailable: {exc}", flush=True)
                return
            self.terminal = terminal
            self.display_mode = "terminal"
            print("DISPLAY: Terminal mode", flush=True)
        if self.fb is not None:
            self.fb.show(terminal.render())

    def exit_terminal_mode(self) -> None:
        with self.mode_lock:
            if self.display_mode != "terminal":
                return
            terminal = self.terminal
            self.terminal = None
            self.display_mode = "relaylink"
        if terminal is not None:
            terminal.close()
        print("DISPLAY: RelayLink mode", flush=True)
        if self.fb is not None:
            self.fb.clear()
            if self.last_local is not None:
                self.fb.show(self.render(self.last_local))

    
    @property
    def hardware_test_active(self) -> bool:
        return self.led_controller.test_active

    @hardware_test_active.setter
    def hardware_test_active(self, value: bool) -> None:
        if not value:
            self.led_controller.cancel_test()

    def _load_fonts(self) -> dict[str, ImageFont.FreeTypeFont | ImageFont.ImageFont]:
        regular = [
            "/usr/share/fonts/truetype/dejavu/DejaVuSansMono.ttf",
            "/usr/share/fonts/truetype/liberation2/LiberationMono-Regular.ttf",
        ]
        bold = [
            "/usr/share/fonts/truetype/dejavu/DejaVuSansMono-Bold.ttf",
            "/usr/share/fonts/truetype/liberation2/LiberationMono-Bold.ttf",
        ]

        def load(paths: list[str], size: int):
            for path in paths:
                if Path(path).is_file():
                    return ImageFont.truetype(path, size)
            return ImageFont.load_default()

        return {
            "tiny": load(regular, 7),
            "small": load(regular, 8),
            "body": load(regular, 9),
            "bold": load(bold, 10),
            "number": load(bold, 13),
            "large": load(bold, 17),
        }

    def _setup_leds(self) -> None:
        if LED is None:
            raise RuntimeError("gpiozero could not be imported")
        outputs: dict[str, Any] = {}
        configured = self.config.get("led_gpios", {})
        if not isinstance(configured, dict):
            raise RuntimeError("led_gpios must map LED roles to BCM GPIO numbers")
        for role in LED_ROLES:
            pin = configured.get(role)
            if pin is None:
                print(f"LED {role}: not configured", flush=True)
                continue
            try:
                output = LED(int(pin), initial_value=False)
                outputs[role] = output
                self.leds.append(output)
                self.led_pairs[role] = [output]
                print(f"LED {role}: GPIO{pin} ready", flush=True)
            except Exception as exc:
                print(f"LED {role} GPIO{pin} unavailable: {exc}", flush=True)
        self.led_controller = LEDController(outputs, self.config.get("blink_rates", {}))

    def _setup_sound(self) -> None:
        pin = self.config.get("piezo_gpio")
        if pin is None:
            print("SOUND: Piezo GPIO not configured", flush=True)
            return
        try:
            self.sound = SoundController.for_gpio(
                int(pin),
                enabled=self.sound_enabled,
            )
            state = "enabled" if self.sound_enabled else "muted"
            print(f"SOUND: Piezo GPIO{pin} ready ({state})", flush=True)
        except Exception as exc:
            print(f"SOUND: Piezo GPIO{pin} unavailable: {exc}", flush=True)

    def _setup_fan_monitor(self) -> None:
        pin = self.config.get("fan_tach_gpio")
        if pin is None or DigitalInputDevice is None:
            return
        try:
            self.fan_sensor = DigitalInputDevice(int(pin), pull_up=True)
            self.fan_sensor.when_activated = self._fan_pulse
            self.fan_monitored = True
            print(f"FAN tach: GPIO{pin} ready", flush=True)
        except Exception as exc:
            print(f"FAN tach GPIO{pin} unavailable: {exc}", flush=True)

    def _fan_pulse(self) -> None:
        with self.fan_lock:
            self.fan_pulses += 1

    def _fan_worker(self) -> None:
        interval = max(0.5, float(self.config.get("fan_poll_seconds", 2.0)))
        pulses_per_revolution = max(1.0, float(self.config.get("fan_pulses_per_revolution", 2)))
        minimum = max(0.0, float(self.config.get("fan_min_rpm", 300)))
        self.stop_event.wait(float(self.config.get("fan_startup_grace_seconds", 5.0)))
        while not self.stop_event.is_set() and self.fan_monitored:
            started = time.monotonic()
            with self.fan_lock:
                self.fan_pulses = 0
            self.stop_event.wait(interval)
            elapsed = max(0.1, time.monotonic() - started)
            with self.fan_lock:
                pulses = self.fan_pulses
            self.fan_rpm = pulses / pulses_per_revolution * 60.0 / elapsed
            self.fan_ok = self.fan_rpm >= minimum

    def _setup_encoder(self) -> None:
        if Button is None or RotaryEncoder is None:
            raise RuntimeError("gpiozero rotary support could not be imported")
        encoder = self.config["encoder_gpios"]
        self.encoder = RotaryEncoder(
            int(encoder["clk"]),
            int(encoder["dt"]),
            max_steps=100000,
            wrap=True,
        )
        direction = -1 if bool(self.config.get("encoder_reverse", False)) else 1
        self.encoder.when_rotated_clockwise = lambda: self._encoder_turn(direction)
        self.encoder.when_rotated_counter_clockwise = lambda: self._encoder_turn(-direction)
        self.encoder_button = Button(
            int(encoder["sw"]),
            pull_up=True,
            bounce_time=float(self.config.get("encoder_button_debounce_seconds", 0.06)),
            hold_time=float(self.config.get("hold_seconds", 3.0)),
            hold_repeat=False,
        )
        self.encoder_button.when_held = self._encoder_held
        self.encoder_button.when_released = self._encoder_released

    def _persist_user_settings(self) -> None:
        preferences = UserPreferences(self.sound_enabled, self.theme_name)
        try:
            self.settings_store.save(preferences)
            self.settings_status = "SAVED"
        except OSError as exc:
            self.settings_status = "SAVE ERROR"
            print(f"SETTINGS: Could not save {self.settings_store.path}: {exc}", flush=True)
        self.settings_status_until = time.monotonic() + 1.5

    def _toggle_sound(self) -> None:
        self.sound_enabled = not self.sound_enabled
        self.config["sound_enabled"] = self.sound_enabled
        self.sound.set_enabled(self.sound_enabled)
        if self.sound_enabled and self.sound_ready:
            self._sync_warning_sound()
        self._persist_user_settings()

    def _toggle_theme(self) -> None:
        self.theme_name = "gruvbox" if self.theme_name == "relaylink" else "relaylink"
        self.config["theme"] = self.theme_name
        self.palette = palette_for(self.theme_name)
        self._persist_user_settings()

    def _encoder_turn(self, direction: int) -> None:
        if self.terminal_mode:
            return
        now = time.monotonic()
        debounce = float(self.config.get("encoder_debounce_seconds", 0.035))
        with self.page_lock:
            if now - self.last_encoder_event < debounce:
                return
            self.last_encoder_event = now
            if self.page not in (self.LED_TEST_PAGE, self.SETTINGS_PAGE):
                self.page = (self.page + direction) % len(self.PAGE_NAMES)
                if self.page == self.LED_TEST_PAGE:
                    self.led_test_selection = (
                        1 if direction > 0 else len(self.LED_TEST_ITEMS) - 1
                    )
                elif self.page == self.SETTINGS_PAGE:
                    self.settings_selection = (
                        0 if direction > 0 else len(self.SETTINGS_ITEMS) - 1
                    )
                return
            if self.page == self.LED_TEST_PAGE:
                next_item = self.led_test_selection + direction
                if next_item >= len(self.LED_TEST_ITEMS):
                    self.page = self.SETTINGS_PAGE
                    self.settings_selection = 0
                elif next_item <= 0:
                    self.page = self.CONVERTER_PAGE
                    self.led_test_selection = 1
                else:
                    self.led_test_selection = next_item
                return
            next_item = self.settings_selection + direction
            if next_item >= len(self.SETTINGS_ITEMS):
                self.page = 0
                self.settings_selection = 0
            elif next_item < 0:
                self.page = self.LED_TEST_PAGE
                self.led_test_selection = len(self.LED_TEST_ITEMS) - 1
                self.settings_selection = 0
            else:
                self.settings_selection = next_item

    def acknowledge_warnings(self) -> None:
        self.warnings.acknowledge_all()
        self.sound.sound_warning_stop()
        self.ack_message_until = time.monotonic() + 1.7

    def _encoder_held(self) -> None:
        if self.terminal_mode:
            return
        self.long_hold = True
        self.acknowledge_warnings()

    def _encoder_released(self) -> None:
        if self.terminal_mode:
            self.long_hold = False
            print("INPUT: Rotary SW -> RelayLink mode", flush=True)
            self.exit_terminal_mode()
            return
        if self.long_hold:
            self.long_hold = False
            return
        with self.page_lock:
            page = self.page
            if page == self.LED_TEST_PAGE:
                selection = self.LED_TEST_ITEMS[self.led_test_selection]
                if selection == "EXIT":
                    self.page = 0
                    return
            elif page == self.SETTINGS_PAGE:
                selection = self.SETTINGS_ITEMS[self.settings_selection]
                if selection == "EXIT":
                    self.page = 0
                    return
            else:
                return
        if page == self.SETTINGS_PAGE:
            if selection == "SOUNDS":
                self._toggle_sound()
            elif selection == "THEME":
                self._toggle_theme()
            return
        role = {"PWR": "power", "I/O": "io"}.get(selection, selection.lower())
        self.led_controller.start_test(role)

    def total_pages(self) -> int:
        return len(self.PAGE_NAMES)

    def _all_leds(self, state: bool) -> None:
        if state:
            self.led_controller.set_normal(
                {role: LedPattern.SOLID for role in LED_ROLES}
            )
        else:
            self.led_controller.all_off()

    def _runtime_leds(self) -> None:
        patterns = warning_led_patterns(
            self.warnings.active(include_acknowledged=False),
            internet_online=self.internet_online,
            io_active=time.monotonic() < self.io_active_until,
            fan_monitored=self.fan_monitored,
            fan_ok=self.fan_ok,
        )
        self.led_controller.set_normal(patterns)
        self.led_controller.update()

    def _led_worker(self) -> None:
        while not self.stop_event.is_set():
            self._runtime_leds()
            self.stop_event.wait(0.04)
        self.led_controller.all_off()

    def _io_worker(self) -> None:
        previous = psutil.disk_io_counters()
        interval = float(self.config.get("io_poll_seconds", 0.1))
        threshold = int(self.config.get("io_activity_min_bytes", 32768))
        hold = float(self.config.get("io_activity_hold_seconds", 0.16))
        while not self.stop_event.is_set():
            current = psutil.disk_io_counters()
            if previous is not None and current is not None:
                delta = (
                    current.read_bytes - previous.read_bytes
                    + current.write_bytes - previous.write_bytes
                )
                operations = (
                    current.read_count - previous.read_count
                    + current.write_count - previous.write_count
                )
                if delta >= threshold or operations >= 3:
                    self.io_active_until = time.monotonic() + hold
            previous = current
            self.stop_event.wait(interval)

    @staticmethod
    def _usb_device_ids(root: Path | None = None) -> set[str] | None:
        base = root or Path("/sys/bus/usb/devices")
        try:
            entries = list(base.iterdir())
        except OSError:
            return None
        devices: set[str] = set()
        for entry in entries:
            try:
                vendor = (entry / "idVendor").read_text().strip()
                product = (entry / "idProduct").read_text().strip()
            except OSError:
                continue
            try:
                serial = (entry / "serial").read_text().strip()
            except OSError:
                serial = ""
            devices.add(f"{entry.name}:{vendor}:{product}:{serial}")
        return devices

    def _usb_worker(self) -> None:
        if not bool(self.config.get("usb_sound_enabled", True)):
            return
        if self.stop_event.wait(max(0.0, float(self.config.get("usb_settle_seconds", 2.0)))):
            return
        known = self._usb_device_ids()
        interval = max(0.1, float(self.config.get("usb_poll_seconds", 0.5)))
        while not self.stop_event.wait(interval):
            current = self._usb_device_ids()
            if current is None:
                continue
            if known is None:
                known = current
                continue
            removed = known - current
            added = current - known
            known = current
            if removed:
                self.sound.sound_usb_out()
            if added:
                self.sound.sound_usb_in()

    def _internet_probe(self) -> tuple[bool, float | None]:
        timeout = float(self.config.get("network_timeout_seconds", 2.0))
        for raw_target in self.config.get("internet_targets", ["1.1.1.1:443"]):
            try:
                host, raw_port = str(raw_target).rsplit(":", 1)
                started = time.monotonic()
                with socket.create_connection((host, int(raw_port)), timeout=timeout):
                    pass
                return True, (time.monotonic() - started) * 1000.0
            except (OSError, ValueError):
                continue
        return False, None

    def _network_worker(self) -> None:
        interval = float(self.config.get("network_poll_seconds", 15.0))
        while not self.stop_event.is_set():
            self._update_interface_state()
            self.internet_online, self.internet_latency_ms = self._internet_probe()
            self.internet_checked = True
            self.stop_event.wait(interval)

    def _update_interface_state(self) -> None:
        stats = psutil.net_if_stats()
        addresses = psutil.net_if_addrs()
        preferred = tuple(self.config.get("network_interfaces", ["eth0", "end0", "wlan0"]))
        candidates = list(preferred) + [name for name in addresses if name not in preferred]
        self.interface_name = "N/A"
        self.interface_up = False
        self.lan_online = False
        for name in candidates:
            if name in ("lo", "tailscale0"):
                continue
            ipv4 = [item.address for item in addresses.get(name, []) if item.family == socket.AF_INET]
            if not ipv4:
                continue
            self.interface_name = name
            self.interface_up = bool(stats.get(name) and stats[name].isup)
            self.lan_online = self.interface_up and any(not ip.startswith("127.") for ip in ipv4)
            return

    @staticmethod
    def _tailscale_is_connected() -> bool:
        try:
            result = subprocess.run(
                ["tailscale", "status", "--json"],
                capture_output=True,
                text=True,
                timeout=1.5,
                check=False,
            )
            payload = json.loads(result.stdout) if result.returncode == 0 else {}
            return payload.get("BackendState") == "Running" and (payload.get("Self") or {}).get("Online") is not False
        except Exception:
            return False

    def _tailscale_worker(self) -> None:
        while not self.stop_event.is_set():
            self.tailscale_connected = self._tailscale_is_connected()
            self.tailscale_checked = True
            self.stop_event.wait(5.0)

    @staticmethod
    def _result_map(result: list[dict[str, Any]]) -> dict[str, tuple[float, float]]:
        values: dict[str, tuple[float, float]] = {}
        for item in result:
            metric = item.get("metric", {})
            key = metric.get("node") or metric.get("instance")
            try:
                timestamp, value = item["value"]
                if key:
                    values[str(key)] = (float(value), float(timestamp))
            except (KeyError, IndexError, TypeError, ValueError):
                continue
        return values

    def _query_optional(self, expression: str) -> dict[str, tuple[float, float]]:
        try:
            return self._result_map(self.prom.query(expression))
        except Exception:
            return {}

    def update_remote(self) -> None:
        interval = float(self.config.get("node_poll_seconds", 10.0))
        if time.monotonic() - self.last_remote_update < interval:
            return
        self.last_remote_update = time.monotonic()
        try:
            up_result = self.prom.query('up{job="node_exporter"}')
            up = self._result_map(up_result)
            cpu = self._query_optional('100-(avg by(node)(rate(node_cpu_seconds_total{job="node_exporter",mode="idle"}[2m]))*100)')
            ram = self._query_optional('100*(1-(node_memory_MemAvailable_bytes{job="node_exporter"}/node_memory_MemTotal_bytes{job="node_exporter"}))')
            disk = self._query_optional('100*(1-(node_filesystem_avail_bytes{job="node_exporter",mountpoint="/",fstype!~"tmpfs|overlay|squashfs"}/node_filesystem_size_bytes{job="node_exporter",mountpoint="/",fstype!~"tmpfs|overlay|squashfs"}))')
            uptime = self._query_optional('time()-node_boot_time_seconds{job="node_exporter"}')
            temp = self._query_optional('max by(node)(node_hwmon_temp_celsius{job="node_exporter",chip=~"platform_coretemp_0|thermal_thermal_zone0"})')
            swap = self._query_optional('100*(1-(node_memory_SwapFree_bytes{job="node_exporter"}/node_memory_SwapTotal_bytes{job="node_exporter"})) and on(node) node_memory_SwapTotal_bytes{job="node_exporter"}>0')
            configured = self.config.get("nodes", {})
            names = set(up) | (set(configured) if isinstance(configured, dict) else set())
            nodes: dict[str, dict[str, Any]] = {}
            for name in sorted(names):
                state_config = configured.get(name, {}) if isinstance(configured, dict) else {}
                expected = str(state_config.get("state", "monitor")).lower()
                up_value = up.get(name)
                online = bool(up_value and up_value[0] == 1.0)
                sample_time = up_value[1] if up_value else None

                def metric(data: dict[str, tuple[float, float]]) -> float | None:
                    return data[name][0] if name in data else None

                nodes[name] = {
                    "name": str(state_config.get("display_name", name)),
                    "online": online,
                    "expected_state": expected,
                    "cpu": metric(cpu),
                    "ram": metric(ram),
                    "disk": metric(disk),
                    "uptime": metric(uptime),
                    "temp": metric(temp),
                    "swap": metric(swap),
                    "sample_age": time.time() - sample_time if sample_time else None,
                }
            self.remote = nodes
            self.prometheus_ok = True
            self.prometheus_checked = True
            self.last_prometheus_error = ""
        except Exception as exc:
            self.prometheus_ok = False
            self.prometheus_checked = True
            self.last_prometheus_error = str(exc)[:80]

    def _remote_worker(self) -> None:
        while not self.stop_event.is_set():
            self.update_remote()
            self.stop_event.wait(0.5)

    @staticmethod
    def _temperature() -> float | None:
        for path in ("/sys/class/thermal/thermal_zone0/temp", "/sys/class/hwmon/hwmon0/temp1_input"):
            try:
                value = float(Path(path).read_text().strip())
                return value / 1000.0 if value > 200 else value
            except (OSError, ValueError):
                continue
        return None

    @staticmethod
    def _storage_error() -> bool | None:
        try:
            return bool(os.statvfs("/").f_flag & getattr(os, "ST_RDONLY", 1))
        except OSError:
            return None

    @staticmethod
    def _power_throttle() -> dict[str, Any]:
        try:
            result = subprocess.run(
                ["vcgencmd", "get_throttled"],
                capture_output=True,
                text=True,
                timeout=1.0,
                check=False,
            )
            raw = result.stdout.strip().split("=", 1)[-1]
            value = int(raw, 16)
            return {"available": result.returncode == 0, "throttled": bool(value & 0xF), "raw": value}
        except (OSError, ValueError, subprocess.TimeoutExpired):
            return {"available": False, "throttled": False, "raw": None}

    def local_stats(self) -> dict[str, Any]:
        memory = psutil.virtual_memory()
        swap = psutil.swap_memory()
        counters = psutil.net_io_counters()
        now = time.monotonic()
        elapsed = max(0.1, now - self.previous_net_time)
        if counters is not None and self.previous_net is not None:
            self.net_rx_rate = max(0.0, counters.bytes_recv - self.previous_net.bytes_recv) / elapsed
            self.net_tx_rate = max(0.0, counters.bytes_sent - self.previous_net.bytes_sent) / elapsed
            self.previous_net = counters
            self.previous_net_time = now
        if now - self.last_power_check >= float(self.config.get("power_poll_seconds", 10.0)):
            self.last_power_check = now
            self.power_status = self._power_throttle()
        return {
            "cpu": psutil.cpu_percent(interval=None),
            "ram": memory.percent,
            "swap": swap.percent,
            "swap_used": swap.used,
            "disk": psutil.disk_usage("/").percent,
            "uptime": max(0.0, time.time() - psutil.boot_time()),
            "temp": self._temperature(),
            "storage_error": self._storage_error(),
        }

    @staticmethod
    def _hysteresis(active: bool, value: float | None, on: float, reset: float) -> bool:
        if value is None:
            return False
        return value > reset if active else value >= on

    def update_warnings(self, local: dict[str, Any]) -> None:
        t = self.config["thresholds"]
        warnings: list[WarningCondition] = []
        local_temp = local.get("temp")
        self.local_temp_alarm = self._hysteresis(
            self.local_temp_alarm,
            local_temp,
            float(t["pi_temp_warning"]),
            float(t["pi_temp_reset"]),
        )
        if self.local_temp_alarm:
            critical = local_temp is not None and local_temp >= float(t["pi_temp_critical"])
            warnings.append(WarningCondition(
                "local_temp", "PI TEMP HIGH", f"{local_temp:.1f} C",
                "critical" if critical else "warning", 10 if critical else 20, "raspberry-pi",
                {"temp": LedPattern.FAST_BLINK if critical else LedPattern.SOLID, "warn": LedPattern.BLINK},
            ))
        if self.fan_monitored and self.fan_ok is False:
            warnings.append(WarningCondition(
                "fan_stopped", "FAN STOPPED", f"{self.fan_rpm or 0:.0f} RPM", "critical", 11, "raspberry-pi",
                {"fan": LedPattern.BLINK, "warn": LedPattern.SOLID},
            ))
        if local.get("storage_error") is True:
            warnings.append(WarningCondition(
                "local_storage_error", "LOCAL STORAGE ERROR", "READ-ONLY FS", "critical", 10, "raspberry-pi",
                {"io": LedPattern.FAST_BLINK, "warn": LedPattern.SOLID},
            ))
        if self.power_status.get("available") and self.power_status.get("throttled"):
            warnings.append(WarningCondition(
                "local_power", "POWER / THROTTLE WARN", "ACTIVE", "critical", 21, "raspberry-pi",
                {"power": LedPattern.BLINK, "warn": LedPattern.SOLID},
            ))
        disk = local.get("disk")
        if disk is not None and disk >= float(t["disk_warning"]):
            critical = disk >= float(t["disk_critical"])
            warnings.append(WarningCondition(
                "local_disk", "LOCAL DISK HIGH", f"{disk:.0f}% USED",
                "critical" if critical else "warning", 12 if critical else 30, "raspberry-pi",
                {"io": LedPattern.SOLID, "warn": LedPattern.BLINK},
            ))
        swap = local.get("swap")
        swap_used = local.get("swap_used") or 0
        if swap is not None and swap >= float(t["swap_warning_percent"]) and swap_used >= int(t["swap_warning_bytes"]):
            warnings.append(WarningCondition(
                "local_swap", "LOCAL SWAP IN USE", f"{swap:.0f}%", "warning", 31, "raspberry-pi",
                {"warn": LedPattern.BLINK, "power": LedPattern.BLINK, "io": LedPattern.BLINK},
            ))
        for metric, title in (("cpu", "PI CPU HIGH"), ("ram", "PI RAM HIGH")):
            value = local.get(metric)
            if value is not None and value >= float(t[f"{metric}_warning"]):
                severity = "critical" if value >= float(t[f"{metric}_critical"]) else "warning"
                warnings.append(WarningCondition(
                    f"local_{metric}", title, f"{value:.0f}%", severity, 35, "raspberry-pi",
                    {"warn": LedPattern.FAST_BLINK if severity == "critical" else LedPattern.BLINK},
                ))
        if self.internet_checked and not self.interface_up:
            warnings.append(WarningCondition(
                "interface_down", "NETWORK INTERFACE DOWN", self.interface_name, "critical", 40, "network",
                {"link": LedPattern.OFF, "warn": LedPattern.BLINK},
            ))
        elif self.internet_checked and self.lan_online and not self.internet_online:
            warnings.append(WarningCondition(
                "internet_down", "INTERNET LINK DOWN", "LAN AVAILABLE", "warning", 41, "network",
                {"link": LedPattern.OFF, "warn": LedPattern.SLOW_BLINK},
            ))
        if self.prometheus_checked and not self.prometheus_ok:
            warnings.append(WarningCondition(
                "prometheus", "RACK TELEMETRY LOST", "PROMETHEUS", "warning", 70, "rack",
                {"link": LedPattern.DOUBLE_BLINK, "warn": LedPattern.SLOW_BLINK},
            ))
        stale_limit = float(t["telemetry_stale_seconds"])
        for key, node in self.remote.items():
            state = node.get("expected_state", "monitor")
            name = str(node.get("name", key)).upper()[:12]
            if state in ("offline", "maintenance", "disabled"):
                continue
            if not node.get("online"):
                if state == "online":
                    warnings.append(WarningCondition(
                        f"node_down:{key}", "NODE UNREACHABLE", name, "critical", 50, name,
                        {"link": LedPattern.BLINK, "warn": LedPattern.SOLID},
                    ))
                continue
            age = node.get("sample_age")
            telemetry_missing = all(node.get(metric) is None for metric in ("cpu", "ram", "disk", "uptime"))
            if telemetry_missing or (age is not None and age > stale_limit):
                warnings.append(WarningCondition(
                    f"node_stale:{key}", "NODE TELEMETRY LOST", name, "warning", 70, name,
                    {"link": LedPattern.DOUBLE_BLINK, "warn": LedPattern.SLOW_BLINK},
                ))
            temp = node.get("temp")
            active = self._hysteresis(
                self.node_temp_alarms.get(key, False), temp,
                float(t["node_temp_warning"]), float(t["node_temp_reset"]),
            )
            self.node_temp_alarms[key] = active
            if active:
                warnings.append(WarningCondition(
                    f"node_temp:{key}", "HIGH NODE TEMP", f"{name} {temp:.1f} C", "warning", 60, name,
                    {"temp": LedPattern.BLINK, "link": LedPattern.BLINK},
                ))
            node_disk = node.get("disk")
            if node_disk is not None and node_disk >= float(t["disk_warning"]):
                severity = "critical" if node_disk >= float(t["disk_critical"]) else "warning"
                warnings.append(WarningCondition(
                    f"node_disk:{key}", "NODE DISK HIGH", f"{name} {node_disk:.0f}%", severity, 61, name,
                    {"io": LedPattern.BLINK, "link": LedPattern.SOLID, "warn": LedPattern.SLOW_BLINK},
                ))
            node_swap = node.get("swap")
            if node_swap is not None and node_swap >= float(t["swap_warning_percent"]):
                warnings.append(WarningCondition(
                    f"node_swap:{key}", "NODE SWAP IN USE", f"{name} {node_swap:.0f}%", "warning", 62, name,
                    {"warn": LedPattern.BLINK, "link": LedPattern.BLINK, "io": LedPattern.BLINK},
                ))
        self.warnings.sync(warnings)
        if self.sound_ready:
            self._sync_warning_sound()

    def _sync_warning_sound(self) -> None:
        if self.warnings.active(include_acknowledged=False):
            self.sound.sound_warning_start()
        else:
            self.sound.sound_warning_stop()

    @staticmethod
    def fmt_uptime(seconds: float | None) -> str:
        if seconds is None:
            return "N/A"
        minutes = int(seconds // 60)
        days, minutes = divmod(minutes, 1440)
        hours, minutes = divmod(minutes, 60)
        return f"{days}D {hours:02}H" if days else f"{hours:02}H {minutes:02}M"

    @staticmethod
    def fmt_rate(value: float) -> str:
        if value >= 1024 * 1024:
            return f"{value / 1024 / 1024:.1f}M"
        if value >= 1024:
            return f"{value / 1024:.0f}K"
        return f"{value:.0f}B"

    @staticmethod
    def ip_address() -> str:
        for name, addresses in psutil.net_if_addrs().items():
            if name in ("lo", "tailscale0"):
                continue
            for address in addresses:
                if address.family == socket.AF_INET and not address.address.startswith("127."):
                    return address.address
        return "NO LAN"

    @staticmethod
    def tailscale_ip() -> str:
        for address in psutil.net_if_addrs().get("tailscale0", []):
            if address.family == socket.AF_INET:
                return address.address
        return "N/A"

    def _header(self, draw: ImageDraw.ImageDraw, title: str) -> None:
        p = self.palette
        draw.rectangle((0, 0, WIDTH - 1, 17), fill=p.panel)
        draw.line((0, 17, WIDTH - 1, 17), fill=p.grid)
        draw.polygon([(0, 0), (15, 0), (10, 5), (0, 5)], fill=p.accent)
        draw.text((5, 6), title[:14], font=self.fonts["bold"], fill=p.text)
        clock = datetime.now().strftime("%H:%M")
        box = draw.textbbox((0, 0), clock, font=self.fonts["small"])
        draw.text((WIDTH - box[2] - 4, 6), clock, font=self.fonts["small"], fill=p.dim)

    def _footer(self, draw: ImageDraw.ImageDraw) -> None:
        p = self.palette
        draw.line((0, 147, WIDTH - 1, 147), fill=p.grid)
        count = len(self.warnings.active(include_acknowledged=True))
        draw.text((4, 150), "OK" if count == 0 else f"!{count}", font=self.fonts["small"], fill=p.ok if count == 0 else p.warning)
        for index in range(len(self.PAGE_NAMES)):
            x = 55 + index * 9
            draw.ellipse((x, 152, x + 3, 155), fill=p.accent if index == self.page else p.grid)

    def _metric(self, draw: ImageDraw.ImageDraw, x: int, y: int, label: str, value: str, color: str | None = None) -> None:
        p = self.palette
        draw.text((x, y), label, font=self.fonts["tiny"], fill=p.dim)
        draw.text((x, y + 9), value, font=self.fonts["bold"], fill=color or p.text)

    def render_overview(self, draw: ImageDraw.ImageDraw, local: dict[str, Any]) -> None:
        p = self.palette
        self._header(draw, "OVERVIEW")
        active = self.warnings.active(include_acknowledged=True)
        status = "NOMINAL" if not active else ("CRITICAL" if active[0]["severity"] == "critical" else "DEGRADED")
        status_color = p.ok if not active else (p.critical if status == "CRITICAL" else p.warning)
        draw.text((7, 26), "RELAYLINK MARK-II", font=self.fonts["bold"], fill=p.text)
        draw.text((7, 40), status, font=self.fonts["large"], fill=status_color)
        online = sum(node.get("online", False) for node in self.remote.values())
        temp = "N/A" if local.get("temp") is None else f"{local['temp']:.1f} C"
        self._metric(draw, 7, 70, "PI TEMP", temp)
        self._metric(draw, 68, 70, "INTERNET", "ONLINE" if self.internet_online else "OFFLINE", p.ok if self.internet_online else p.warning)
        self._metric(draw, 7, 101, "RACK NODES", f"{online}/{len(self.remote)} ONLINE")
        self._metric(draw, 68, 101, "WARNINGS", str(len(active)), p.ok if not active else p.warning)

    def render_pi(self, draw: ImageDraw.ImageDraw, local: dict[str, Any]) -> None:
        self._header(draw, "RASPBERRY PI")
        values = [
            ("CPU LOAD", f"{local['cpu']:.0f}%"),
            ("RAM", f"{local['ram']:.0f}%"),
            ("SWAP", f"{local['swap']:.1f}%"),
            ("STORAGE", f"{local['disk']:.0f}%"),
            ("TEMP", "N/A" if local["temp"] is None else f"{local['temp']:.1f} C"),
            ("UPTIME", self.fmt_uptime(local["uptime"])),
        ]
        for index, (label, value) in enumerate(values):
            self._metric(draw, 7 + (index % 2) * 62, 27 + (index // 2) * 37, label, value)

    def render_rack(self, draw: ImageDraw.ImageDraw) -> None:
        p = self.palette
        self._header(draw, "RACK NODES")
        if not self.remote:
            draw.text((24, 67), "NO NODE DATA", font=self.fonts["bold"], fill=p.warning)
            return
        y = 25
        for node in list(self.remote.values())[:8]:
            state = node.get("expected_state", "monitor")
            if state in ("offline", "disabled"):
                label, color = "OFF", p.dim
            elif state == "maintenance":
                label, color = "MAINT", p.blue
            elif node.get("online"):
                label, color = "ONLINE", p.ok
            else:
                label, color = "UNREACH", p.critical if state == "online" else p.warning
            draw.text((6, y), str(node["name"]).upper()[:10], font=self.fonts["small"], fill=p.text)
            box = draw.textbbox((0, 0), label, font=self.fonts["small"])
            draw.text((122 - box[2], y), label, font=self.fonts["small"], fill=color)
            y += 15

    def render_network(self, draw: ImageDraw.ImageDraw) -> None:
        p = self.palette
        self._header(draw, "NETWORK")
        latency = "N/A" if self.internet_latency_ms is None else f"{self.internet_latency_ms:.0f} MS"
        rows = [
            ("IFACE", self.interface_name.upper(), p.text),
            ("IP", self.ip_address(), p.blue),
            ("LAN", "UP" if self.lan_online else "DOWN", p.ok if self.lan_online else p.warning),
            ("INTERNET", "ONLINE" if self.internet_online else "OFFLINE", p.ok if self.internet_online else p.critical),
            ("LATENCY", latency, p.text),
            ("RX/TX", f"{self.fmt_rate(self.net_rx_rate)}/{self.fmt_rate(self.net_tx_rate)}", p.text),
        ]
        for index, (label, value, color) in enumerate(rows):
            y = 25 + index * 19
            draw.text((6, y), label, font=self.fonts["tiny"], fill=p.dim)
            draw.text((47, y), value[:14], font=self.fonts["small"], fill=color)
            draw.line((6, y + 12, 121, y + 12), fill=p.grid)

    def render_warnings(self, draw: ImageDraw.ImageDraw) -> None:
        p = self.palette
        active = self.warnings.active(include_acknowledged=True)
        self._header(draw, f"WARNINGS {len(active)}")
        if not active:
            draw.ellipse((44, 42, 84, 82), outline=p.ok, width=4)
            draw.line((54, 63, 63, 72), fill=p.ok, width=3)
            draw.line((63, 72, 77, 53), fill=p.ok, width=3)
            draw.text((24, 96), "SYSTEMS NOMINAL", font=self.fonts["bold"], fill=p.ok)
            return
        rotate = float(self.config.get("warning_rotate_seconds", 3.0))
        warning = active[int(time.monotonic() / max(1.0, rotate)) % len(active)]
        color = p.critical if warning["severity"] == "critical" else p.warning
        draw.text((7, 29), warning["severity"].upper(), font=self.fonts["small"], fill=color)
        draw.text((7, 48), warning["title"][:20], font=self.fonts["bold"], fill=p.text)
        draw.text((7, 65), warning["detail"][:23] or "NO DETAIL", font=self.fonts["body"], fill=color)
        draw.text((7, 91), f"SRC {warning['source'][:16]}", font=self.fonts["tiny"], fill=p.dim)
        stamp = datetime.fromtimestamp(warning["last_seen"]).strftime("%H:%M:%S")
        draw.text((7, 103), f"LAST {stamp}", font=self.fonts["tiny"], fill=p.dim)
        if warning["acknowledged"]:
            draw.text((7, 119), "ACK - MONITORING", font=self.fonts["small"], fill=p.blue)
        else:
            draw.text((7, 119), "HOLD 3S TO ACK", font=self.fonts["small"], fill=p.warning)

    def render_converter(self, draw: ImageDraw.ImageDraw) -> None:
        p = self.palette
        with self.page_lock:
            entered = self.converter_input
            result = dict(self.converter_result) if self.converter_result else None
            error = self.converter_error
        self._header(draw, "CONVERTER")
        draw.text((6, 22), "DECIMAL I32 + ENTER", font=self.fonts["tiny"], fill=p.dim)
        draw.rectangle((5, 33, 122, 48), outline=p.accent)
        draw.text((8, 35), (entered or "_")[-16:], font=self.fonts["body"], fill=p.text)
        if error:
            draw.text((6, 57), error, font=self.fonts["small"], fill=p.critical)
            draw.text((6, 75), "RANGE", font=self.fonts["tiny"], fill=p.dim)
            draw.text((6, 85), "-2147483648", font=self.fonts["small"], fill=p.text)
            draw.text((6, 97), "TO 2147483647", font=self.fonts["small"], fill=p.text)
        elif result is not None:
            draw.text((6, 53), "DEC", font=self.fonts["tiny"], fill=p.dim)
            draw.text((34, 52), result["decimal"], font=self.fonts["small"], fill=p.text)
            draw.text((6, 69), "BIN", font=self.fonts["tiny"], fill=p.dim)
            binary = result["binary"]
            binary_lines = [binary[index:index + 16] for index in range(0, len(binary), 16)]
            for index, line in enumerate(binary_lines[:2]):
                draw.text((6, 79 + index * 11), line, font=self.fonts["small"], fill=p.blue)
            draw.text((6, 105), "HEX", font=self.fonts["tiny"], fill=p.dim)
            draw.text((34, 104), result["hexadecimal"], font=self.fonts["body"], fill=p.accent)
        else:
            draw.text((16, 65), "USB KEYBOARD READY", font=self.fonts["small"], fill=p.ok)
            draw.text((13, 82), "TYPE AN INTEGER", font=self.fonts["body"], fill=p.text)
            draw.text((18, 98), "THEN PRESS ENTER", font=self.fonts["tiny"], fill=p.dim)
        draw.text((6, 135), "BACKSPACE EDITS", font=self.fonts["tiny"], fill=p.dim)

    def render_led_test(self, draw: ImageDraw.ImageDraw) -> None:
        p = self.palette
        self._header(draw, "LED TEST")
        selection = self.LED_TEST_ITEMS[self.led_test_selection]
        draw.text((7, 28), "ROTATE TO SELECT", font=self.fonts["tiny"], fill=p.dim)
        draw.rectangle((7, 48, 120, 82), outline=p.accent, width=2)
        box = draw.textbbox((0, 0), selection, font=self.fonts["large"])
        draw.text(((WIDTH - box[2]) // 2, 56), selection, font=self.fonts["large"], fill=p.text)
        if self.led_controller.test_active:
            draw.text((19, 96), "TEST RUNNING...", font=self.fonts["bold"], fill=p.warning)
            draw.text((12, 111), "STATUS RESTORES AUTO", font=self.fonts["tiny"], fill=p.dim)
        else:
            draw.text((22, 98), "PRESS TO TEST", font=self.fonts["bold"], fill=p.ok)
        draw.text((11, 128), "EDGE ROTATION EXITS", font=self.fonts["tiny"], fill=p.dim)

    def render_settings(self, draw: ImageDraw.ImageDraw) -> None:
        p = self.palette
        self._header(draw, "SETTINGS")
        values = (
            "ON" if self.sound_enabled else "OFF",
            "GRUVBOX" if self.theme_name == "gruvbox" else "RELAYLINK",
            ">",
        )
        for index, (label, value) in enumerate(zip(self.SETTINGS_ITEMS, values)):
            y = 29 + index * 32
            selected = index == self.settings_selection
            if selected:
                draw.rectangle((5, y - 4, 122, y + 19), fill=p.panel, outline=p.accent)
            draw.text((10, y), label, font=self.fonts["small"], fill=p.text if selected else p.dim)
            box = draw.textbbox((0, 0), value, font=self.fonts["small"])
            draw.text((117 - box[2], y), value, font=self.fonts["small"], fill=p.accent if selected else p.text)
        status = self.settings_status if time.monotonic() < self.settings_status_until else "PRESS TO CHANGE"
        color = p.critical if status == "SAVE ERROR" else p.ok if status == "SAVED" else p.dim
        box = draw.textbbox((0, 0), status, font=self.fonts["tiny"])
        draw.text(((WIDTH - box[2]) // 2, 128), status, font=self.fonts["tiny"], fill=color)

    def _render_overlay(self, draw: ImageDraw.ImageDraw) -> None:
        p = self.palette
        if time.monotonic() < self.ack_message_until:
            draw.rectangle((2, 119, 125, 146), fill=p.panel, outline=p.ok)
            draw.text((7, 125), "WARNINGS ACKNOWLEDGED", font=self.fonts["small"], fill=p.ok)
            draw.text((15, 136), "MONITORING CONTINUES", font=self.fonts["tiny"], fill=p.dim)
            return
        if self.page in (4, self.CONVERTER_PAGE, self.SETTINGS_PAGE):
            return
        pending = self.warnings.active(include_acknowledged=False)
        if not pending:
            return
        warning = pending[int(time.monotonic() / 3.0) % len(pending)]
        color = p.critical if warning["severity"] == "critical" else p.warning
        draw.rectangle((2, 118, 125, 146), fill=p.panel, outline=color)
        draw.text((7, 122), warning["title"][:20], font=self.fonts["small"], fill=color)
        draw.text((7, 134), warning["detail"][:22], font=self.fonts["tiny"], fill=p.text)

    def render(self, local: dict[str, Any]) -> Image.Image:
        image = Image.new("RGB", (WIDTH, HEIGHT), self.palette.bg)
        draw = ImageDraw.Draw(image)
        with self.page_lock:
            page = self.page
        if page == 0:
            self.render_overview(draw, local)
        elif page == 1:
            self.render_pi(draw, local)
        elif page == 2:
            self.render_rack(draw)
        elif page == 3:
            self.render_network(draw)
        elif page == 4:
            self.render_warnings(draw)
        elif page == self.CONVERTER_PAGE:
            self.render_converter(draw)
        elif page == self.LED_TEST_PAGE:
            self.render_led_test(draw)
        else:
            self.render_settings(draw)
        self._render_overlay(draw)
        self._footer(draw)
        return image

    @staticmethod
    def _smootherstep(value: float) -> float:
        value = max(0.0, min(1.0, value))
        return value**3 * (value * (value * 6 - 15) + 10)

    def _transition(self, start: Image.Image, end: Image.Image, duration: float, fps: float) -> None:
        assert self.fb is not None
        frames = max(1, round(max(0.0, duration) * fps))
        started = time.monotonic()
        for frame in range(1, frames + 1):
            wait = started + frame * duration / frames - time.monotonic()
            if wait > 0:
                time.sleep(wait)
            self.fb.show(Image.blend(start, end, self._smootherstep(frame / frames)))

    def _boot_splash(self) -> Image.Image:
        image = Image.new("RGB", (WIDTH, HEIGHT), "black")
        draw = ImageDraw.Draw(image)
        p = self.palette
        draw.rectangle((5, 5, WIDTH - 6, HEIGHT - 6), outline=p.grid, width=2)
        draw.line((16, 46, WIDTH - 17, 46), fill=p.accent, width=2)
        for text, font, y, color in (
            ("RELAYLINK", self.fonts["large"], 57, p.text),
            ("MARK-II", self.fonts["bold"], 82, p.accent),
            ("INITIALIZING", self.fonts["tiny"], 112, p.dim),
        ):
            bounds = draw.textbbox((0, 0), text, font=font)
            draw.text(((WIDTH - bounds[2]) // 2, y), text, font=font, fill=color)
        return image

    def _boot_animation(self, dashboard: Image.Image) -> None:
        if self.fb is None:
            return
        try:
            black = Image.new("RGB", (WIDTH, HEIGHT), "black")
            logo = self._boot_splash()
            self.fb.show(black)
            fps = max(10.0, float(self.config.get("boot_fps", 30)))
            self._transition(black, logo, float(self.config.get("boot_fade_in_seconds", 0.7)), fps)
            self.sound.sound_startup()
            self.stop_event.wait(float(self.config.get("boot_hold_seconds", 1.4)))
            self._transition(logo, dashboard, float(self.config.get("boot_fade_out_seconds", 0.65)), fps)
        except Exception as exc:
            print(f"Boot animation failed: {exc}", flush=True)
            self.fb.show(dashboard)

    @staticmethod
    def _system_is_stopping() -> bool:
        if Path("/run/systemd/shutdown/scheduled").exists():
            return True
        try:
            result = subprocess.run(
                ["systemctl", "is-system-running"],
                capture_output=True,
                text=True,
                timeout=0.5,
                check=False,
            )
            return result.stdout.strip() == "stopping"
        except (OSError, subprocess.TimeoutExpired):
            return False

    def request_stop(self) -> None:
        self.stop_event.set()

    def run(self) -> None:
        workers: list[threading.Thread] = []
        try:
            self.led_controller.start_startup(
                float(self.config.get("startup_lamp_test_seconds", 3.0)),
                float(self.config.get("startup_power_blink_seconds", 2.0)),
            )
            workers = [
                threading.Thread(target=self._led_worker, name="relaylink-led", daemon=True),
                threading.Thread(target=self._io_worker, name="relaylink-io", daemon=True),
                threading.Thread(target=self._usb_worker, name="relaylink-usb", daemon=True),
                threading.Thread(target=self._fan_worker, name="relaylink-fan", daemon=True),
                threading.Thread(target=self._network_worker, name="relaylink-network", daemon=True),
                threading.Thread(target=self._tailscale_worker, name="relaylink-tailscale", daemon=True),
                threading.Thread(target=self._remote_worker, name="relaylink-nodes", daemon=True),
            ]
            for worker in workers:
                worker.start()
            local = self.local_stats()
            self.last_local = local
            self.update_warnings(local)
            self._boot_animation(self.render(local))
            self.sound_ready = True
            self._sync_warning_sound()
            print("DISPLAY: RelayLink mode", flush=True)
            if self.keyboard is not None:
                self.keyboard.start()
            api_config = self.config.get("control_api", {})
            if api_config.get("enabled") and ControlAPI is not None:
                try:
                    self.control_api = ControlAPI(self, self.config)
                    self.control_api.start()
                except Exception as exc:
                    print(f"Control API failed: {exc}", flush=True)
            monitor_interval = float(self.config.get("frame_interval_seconds", 0.5))
            last_monitor = time.monotonic()
            while not self.stop_event.is_set():
                started = time.monotonic()
                try:
                    if started - last_monitor >= monitor_interval:
                        local = self.local_stats()
                        self.last_local = local
                        self.update_warnings(local)
                        last_monitor = started
                    with self.mode_lock:
                        terminal = self.terminal if self.display_mode == "terminal" else None
                    image = terminal.render() if terminal is not None else self.render(local)
                    assert self.fb is not None
                    self.fb.show(image)
                except Exception as exc:
                    print(f"Monitor frame failed: {exc}", flush=True)
                target_interval = (
                    float(self.config.get("terminal_frame_interval_seconds", 0.08))
                    if self.terminal_mode
                    else monitor_interval
                )
                remaining = target_interval - (time.monotonic() - started)
                self.stop_event.wait(max(0.01, remaining))
        finally:
            rebooting = self._system_is_stopping()
            self.sound_ready = False
            self.sound.sound_warning_stop()
            if rebooting:
                self.sound.sound_reboot()
            self.stop_event.set()
            if self.keyboard is not None:
                self.keyboard.close()
            with self.mode_lock:
                terminal = self.terminal
                self.terminal = None
            if terminal is not None:
                terminal.close()
            if self.control_api is not None:
                self.control_api.close()
            for worker in workers:
                worker.join(timeout=2.0)
            if rebooting:
                self.sound.wait_idle(timeout=1.2)
            self.sound.close()
            self.led_controller.all_off()
            if self.fan_sensor is not None:
                self.fan_sensor.close()
            if self.encoder_button is not None:
                self.encoder_button.close()
            if self.encoder is not None:
                self.encoder.close()
            for led in self.leds:
                led.close()
            if self.fb is not None:
                self.fb.close()
            self.warnings.close()

    def create_preview(self, destination: Path) -> None:
        self.remote = {}
        local = {"cpu": None, "ram": None, "swap": None, "swap_used": 0, "disk": None, "uptime": None, "temp": None, "storage_error": None}
        self.render(local).resize((512, 640), Image.Resampling.NEAREST).save(destination)


def load_config(path: Path) -> dict[str, Any]:
    with path.open() as handle:
        config = json.load(handle)
    if int(config.get("display_rotation", 180)) not in (0, 180):
        raise ValueError("display_rotation must be 0 or 180")
    return config


def main() -> None:
    parser = argparse.ArgumentParser(description="RelayLink Mark-II V2 rack panel")
    parser.add_argument("--config", default="/opt/rackpanel/config.json")
    parser.add_argument("--preview", metavar="PNG")
    args = parser.parse_args()
    panel = RackPanel(load_config(Path(args.config)), preview=bool(args.preview))
    if args.preview:
        try:
            panel.create_preview(Path(args.preview))
        finally:
            panel.warnings.close()
    else:
        def stop_handler(signum: int, _frame: Any) -> None:
            print(f"SYSTEM: Signal {signum}, stopping RelayLink", flush=True)
            panel.request_stop()

        signal.signal(signal.SIGTERM, stop_handler)
        signal.signal(signal.SIGINT, stop_handler)
        panel.run()


if __name__ == "__main__":
    main()
