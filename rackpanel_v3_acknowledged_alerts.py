#!/usr/bin/env python3
from __future__ import annotations

import argparse
import json
import math
import os
import socket
import sqlite3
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

from PIL import Image, ImageDraw, ImageFont, ImageOps
import psutil

try:
    from gpiozero import Button, LED
except Exception:
    Button = None
    LED = None

try:
    from relaylink_api import ControlAPI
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


class PrometheusClient:
    def __init__(self, base_url: str, timeout: float = 2.5) -> None:
        self.url = base_url.rstrip("/") + "/api/v1/query"
        self.timeout = timeout

    def query(self, expression: str) -> list[dict[str, Any]]:
        params = urllib.parse.urlencode({"query": expression})
        request = urllib.request.Request(
            f"{self.url}?{params}",
            headers={"User-Agent": "Loki-RackPanel/1.0"},
        )
        with urllib.request.urlopen(request, timeout=self.timeout) as response:
            payload = json.load(response)
        if payload.get("status") != "success":
            raise RuntimeError(payload.get("error", "Prometheus query failed"))
        return payload["data"]["result"]


class WarningStore:
    def __init__(self, path: Path) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(path, check_same_thread=False)
        self.db.execute(
            """
            CREATE TABLE IF NOT EXISTS warnings (
                warning_key TEXT PRIMARY KEY,
                message TEXT NOT NULL,
                severity TEXT NOT NULL,
                active INTEGER NOT NULL DEFAULT 1,
                acknowledged INTEGER NOT NULL DEFAULT 0,
                first_seen REAL NOT NULL,
                last_seen REAL NOT NULL
            )
            """
        )
        self.db.commit()
        self.lock = threading.Lock()

    def sync(self, current: dict[str, tuple[str, str]]) -> None:
        now = time.time()
        with self.lock:
            known = {
                row[0]
                for row in self.db.execute(
                    "SELECT warning_key FROM warnings WHERE active = 1"
                )
            }
            for key, (message, severity) in current.items():
                if key in known:
                    self.db.execute(
                        """
                        UPDATE warnings
                        SET message=?, severity=?, last_seen=?
                        WHERE warning_key=?
                        """,
                        (message, severity, now, key),
                    )
                else:
                    self.db.execute(
                        """
                        INSERT INTO warnings
                        (warning_key, message, severity, active, acknowledged,
                         first_seen, last_seen)
                        VALUES (?, ?, ?, 1, 0, ?, ?)
                        ON CONFLICT(warning_key) DO UPDATE SET
                            message=excluded.message,
                            severity=excluded.severity,
                            active=1,
                            acknowledged=0,
                            first_seen=excluded.first_seen,
                            last_seen=excluded.last_seen
                        """,
                        (key, message, severity, now, now),
                    )

            for key in known - set(current):
                self.db.execute(
                    "UPDATE warnings SET active=0 WHERE warning_key=?",
                    (key,),
                )
            self.db.commit()

    def acknowledge_all(self) -> None:
        with self.lock:
            self.db.execute(
                "UPDATE warnings SET acknowledged=1 WHERE active=1"
            )
            self.db.commit()

    def active(self, include_acknowledged: bool = True) -> list[dict[str, Any]]:
        sql = """
            SELECT warning_key, message, severity, acknowledged, first_seen
            FROM warnings
            WHERE active=1
        """
        if not include_acknowledged:
            sql += " AND acknowledged=0"
        sql += """
            ORDER BY
              CASE severity
                WHEN 'critical' THEN 0
                WHEN 'warning' THEN 1
                ELSE 2
              END,
              first_seen
        """
        with self.lock:
            rows = list(self.db.execute(sql))
        return [
            {
                "key": key,
                "message": message,
                "severity": severity,
                "acknowledged": bool(ack),
                "first_seen": first_seen,
            }
            for key, message, severity, ack, first_seen in rows
        ]


class Framebuffer:
    def __init__(self, path: str) -> None:
        self.path = path
        self.handle = open(path, "r+b", buffering=0)
        self.row_bytes = WIDTH * 2
        self.stride = self.row_bytes

        framebuffer_name = Path(path).name
        stride_path = (
            Path("/sys/class/graphics") / framebuffer_name / "stride"
        )
        try:
            detected_stride = int(stride_path.read_text().strip())
            if detected_stride < self.row_bytes:
                raise RuntimeError(
                    f"{path} stride is {detected_stride}, expected at least "
                    f"{self.row_bytes} bytes"
                )
            self.stride = detected_stride
        except FileNotFoundError:
            pass
        except ValueError as exc:
            raise RuntimeError(
                f"Invalid framebuffer stride in {stride_path}"
            ) from exc

        # fbcon may share the panel framebuffer with the application. Its
        # blinking cursor otherwise draws an underscore over our frames.
        cursor_blink = Path("/sys/class/graphics/fbcon/cursor_blink")
        try:
            cursor_blink.write_text("0")
        except OSError:
            pass

    def show(self, image: Image.Image) -> None:
        if image.size != (WIDTH, HEIGHT):
            raise ValueError(
                f"Expected a {WIDTH}x{HEIGHT} frame, got "
                f"{image.width}x{image.height}"
            )
        rgb = image.convert("RGB")
        pixels = array(
            "H",
            (
                ((r & 0xF8) << 8)
                | ((g & 0xFC) << 3)
                | (b >> 3)
                for r, g, b in rgb.getdata()
            ),
        )
        if sys.byteorder != "little":
            pixels.byteswap()

        pixel_data = memoryview(pixels).cast("B")
        if self.stride == self.row_bytes:
            data = pixel_data
        else:
            padded = bytearray(self.stride * HEIGHT)
            for row in range(HEIGHT):
                source_start = row * self.row_bytes
                target_start = row * self.stride
                padded[target_start : target_start + self.row_bytes] = (
                    pixel_data[source_start : source_start + self.row_bytes]
                )
            data = memoryview(padded)

        self.handle.seek(0)
        written = 0
        while written < len(data):
            count = self.handle.write(data[written:])
            if count is None or count <= 0:
                raise OSError(
                    f"Short framebuffer write after {written} of "
                    f"{len(data)} bytes"
                )
            written += count

    def close(self) -> None:
        self.handle.close()


class RackPanel:
    PAGE_NAMES = ["OVERVIEW", "LOCAL", "NETWORK", "TERMINAL", "WARNINGS", "RACK"]

    def __init__(self, config: dict[str, Any], preview: bool = False) -> None:
        self.config = config
        self.preview = preview
        self.palette = Palette()
        self.prom = PrometheusClient(config["prometheus_url"])
        self.warnings = WarningStore(Path(config["warning_db"]))
        self.page = 0
        self.long_hold = False
        self.last_button_event = 0.0
        self.remote: dict[str, dict[str, Any]] = {}
        self.prometheus_ok = False
        self.prometheus_checked = False
        self.last_prometheus_error = ""
        self.stop_event = threading.Event()
        self.last_remote_update = 0.0
        self.previous_net = psutil.net_io_counters()
        self.previous_net_time = time.monotonic()
        self.net_rx_rate = 0.0
        self.net_tx_rate = 0.0
        self.fonts = self._load_fonts()
        self.fb = None if preview else Framebuffer(config["framebuffer"])
        self.button = None
        self.leds: list[Any] = []
        self.led_pairs: dict[str, list[Any]] = {}
        self.tailscale_connected = False
        self.tailscale_checked = False
        self.ack_message_until = 0.0
        self.hardware_test_active = False
        self.control_api = None
        if not preview:
            self._setup_leds()
            self._setup_button()

    def _load_fonts(self) -> dict[str, ImageFont.FreeTypeFont | ImageFont.ImageFont]:
        candidates = [
            "/usr/share/fonts/truetype/dejavu/DejaVuSansMono.ttf",
            "/usr/share/fonts/truetype/liberation2/LiberationMono-Regular.ttf",
        ]
        bold_candidates = [
            "/usr/share/fonts/truetype/dejavu/DejaVuSansMono-Bold.ttf",
            "/usr/share/fonts/truetype/liberation2/LiberationMono-Bold.ttf",
        ]

        def load(paths: list[str], size: int):
            for path in paths:
                if Path(path).exists():
                    return ImageFont.truetype(path, size)
            return ImageFont.load_default()

        return {
            "tiny": load(candidates, 7),
            "small": load(candidates, 8),
            "body": load(candidates, 9),
            "bold": load(bold_candidates, 10),
            "number": load(bold_candidates, 13),
            "large": load(bold_candidates, 17),
        }

    def _setup_button(self) -> None:
        if Button is None:
            raise RuntimeError("gpiozero kunde inte importeras")
        pin = int(self.config["button_gpio"])
        self.button = Button(
            pin,
            pull_up=True,
            bounce_time=0.06,
            hold_time=float(self.config["hold_seconds"]),
            hold_repeat=False,
        )
        self.button.when_held = self._button_held
        self.button.when_released = self._button_released

    def _setup_leds(self) -> None:
        """Create two LEDs for each front-panel function."""
        self.leds = []
        self.led_pairs = {}
        if LED is None:
            return

        configured = self.config.get("led_pairs")
        if not isinstance(configured, dict):
            # Backward compatibility: pair sequential led_gpios.
            pins = [int(pin) for pin in self.config.get("led_gpios", [])]
            configured = {
                "power": pins[0:2],
                "io": pins[2:4],
                "link": pins[4:6],
                "warn": pins[6:8],
            }

        for role in ("power", "io", "link", "warn"):
            pair: list[Any] = []
            raw_pins = configured.get(role, [])
            if not isinstance(raw_pins, list):
                raw_pins = []

            for raw_pin in raw_pins[:2]:
                try:
                    led = LED(int(raw_pin), initial_value=False)
                    pair.append(led)
                    self.leds.append(led)
                    print(
                        f"LED {role}: GPIO{raw_pin} ready",
                        flush=True,
                    )
                except Exception as exc:
                    print(
                        f"LED {role} on GPIO {raw_pin} failed: {exc}",
                        flush=True,
                    )

            self.led_pairs[role] = pair

    def _set_led_pair(self, role: str, state: bool) -> None:
        for led in self.led_pairs.get(role, []):
            led.on() if state else led.off()

    def _all_leds(self, state: bool) -> None:
        for led in self.leds:
            led.on() if state else led.off()

    def _runtime_leds(self) -> None:
        """Drive the four paired front-panel indicators."""
        if self.hardware_test_active:
            return
        now = time.monotonic()

        # POWER: fixed light for as long as the application is alive.
        self._set_led_pair("power", True)

        # WARN is tied only to unacknowledged alarms. Ordinary warnings
        # light steadily; critical alarms blink.
        pending_warnings = self.warnings.active(
            include_acknowledged=False
        )
        unacknowledged = bool(pending_warnings)
        has_critical = any(
            item["severity"] == "critical"
            for item in pending_warnings
        )

        # Shared phase makes LINK and WARN blink in sync for a lost
        # Tailscale connection. After acknowledgement LINK keeps blinking
        # as a live status indicator while WARN goes dark.
        disconnected_blink = int(now * 2.0) % 2 == 0
        warning_blink = int(now * 5.0) % 2 == 0

        if self.tailscale_connected:
            self._set_led_pair("link", True)
            self._set_led_pair(
                "warn",
                (
                    warning_blink
                    if has_critical
                    else unacknowledged
                ),
            )
        else:
            self._set_led_pair("link", disconnected_blink)
            self._set_led_pair(
                "warn",
                disconnected_blink if unacknowledged else False,
            )

    def _tailscale_is_connected(self) -> bool:
        try:
            result = subprocess.run(
                ["tailscale", "status", "--json"],
                capture_output=True,
                text=True,
                timeout=1.5,
                check=False,
            )
            if result.returncode != 0:
                return False

            payload = json.loads(result.stdout)
            if payload.get("BackendState") != "Running":
                return False

            self_info = payload.get("Self") or {}
            # Older versions may omit Online; Running is then sufficient.
            return self_info.get("Online") is not False
        except Exception:
            return False

    def _tailscale_worker(self) -> None:
        while not self.stop_event.is_set():
            self.tailscale_connected = self._tailscale_is_connected()
            self.tailscale_checked = True
            self.stop_event.wait(2.0)

    def _io_worker(self) -> None:
        """Pulse both I/O LEDs while the Raspberry Pi performs disk I/O."""
        previous = psutil.disk_io_counters()
        if previous is None:
            self._set_led_pair("io", False)
            return

        while not self.stop_event.is_set():
            if self.hardware_test_active:
                self.stop_event.wait(0.08)
                continue
            current = psutil.disk_io_counters()
            active = False

            if current is not None:
                active = (
                    current.read_bytes != previous.read_bytes
                    or current.write_bytes != previous.write_bytes
                    or current.read_count != previous.read_count
                    or current.write_count != previous.write_count
                )
                previous = current

            self._set_led_pair("io", active)
            self.stop_event.wait(0.08)

        self._set_led_pair("io", False)

    def _blink_leds(
        self, flashes: int = 1, on_time: float = 0.75, off_time: float = 0.15
    ) -> None:
        for _ in range(flashes):
            self._all_leds(True)
            time.sleep(on_time)
            self._all_leds(False)
            time.sleep(off_time)

    @staticmethod
    def _smootherstep(progress: float) -> float:
        progress = max(0.0, min(1.0, progress))
        return progress * progress * progress * (
            progress * (progress * 6.0 - 15.0) + 10.0
        )

    def _boot_led_progress(self, progress: float, reverse: bool = False) -> None:
        roles = ("power", "io", "link", "warn")
        lit = min(len(roles), max(0, math.ceil(progress * len(roles))))
        for index, role in enumerate(roles):
            enabled = index < lit
            self._set_led_pair(role, not enabled if reverse else enabled)

    def _transition(
        self,
        start: Image.Image,
        end: Image.Image,
        duration: float,
        fps: float,
        *,
        led_reverse: bool = False,
    ) -> None:
        assert self.fb is not None
        if duration <= 0.0:
            self.fb.show(end)
            return

        frames = max(1, round(duration * fps))
        started = time.monotonic()
        for frame in range(1, frames + 1):
            target_time = started + frame * duration / frames
            remaining = target_time - time.monotonic()
            if remaining > 0.0:
                time.sleep(remaining)
            progress = frame / frames
            alpha = self._smootherstep(progress)
            self.fb.show(Image.blend(start, end, alpha))
            self._boot_led_progress(progress, reverse=led_reverse)

    def _boot_animation(self, dashboard: Image.Image) -> None:
        if self.fb is None:
            return
        logo_path = Path(self.config.get("boot_logo", ""))
        if not logo_path.is_file():
            self.fb.show(dashboard)
            return
        try:
            # Blank first, before decoding the large source asset, so no
            # console content remains visible during image preparation.
            black = Image.new("RGB", (WIDTH, HEIGHT), "black")
            self.fb.show(black)
            self._all_leds(False)
            with Image.open(logo_path) as source:
                logo = ImageOps.exif_transpose(source).convert("RGB")
            logo = ImageOps.fit(
                logo, (WIDTH, HEIGHT), method=Image.Resampling.LANCZOS
            )
            fps = max(10.0, float(self.config.get("boot_fps", 30.0)))
            fade_in = max(
                0.0,
                float(self.config.get("boot_fade_in_seconds", 0.7)),
            )
            hold = max(0.0, float(self.config.get("boot_hold_seconds", 0.4)))
            fade_out = max(
                0.0,
                float(self.config.get("boot_fade_out_seconds", 0.65)),
            )

            self._transition(black, logo, fade_in, fps)
            if hold > 0.0:
                time.sleep(hold)
            self._transition(
                logo,
                dashboard,
                fade_out,
                fps,
                led_reverse=True,
            )
            self._all_leds(False)
        except Exception as exc:
            self._all_leds(False)
            print(f"Boot animation failed: {exc}", flush=True)
            self.fb.show(dashboard)

    def _button_held(self) -> None:
        self.long_hold = True
        self.warnings.acknowledge_all()
        self.ack_message_until = time.monotonic() + 1.5

    def _button_released(self) -> None:
        now = time.monotonic()
        if now - self.last_button_event < 0.15:
            return
        self.last_button_event = now
        if self.long_hold:
            self.long_hold = False
            return
        self.page = (self.page + 1) % self.total_pages()

    def total_pages(self) -> int:
        return len(self.PAGE_NAMES) + len(self.remote)

    @staticmethod
    def _safe_float(result: list[dict[str, Any]]) -> float | None:
        if not result:
            return None
        try:
            return float(result[0]["value"][1])
        except (KeyError, IndexError, TypeError, ValueError):
            return None

    @staticmethod
    def _result_map(
        result: list[dict[str, Any]], label: str = "node"
    ) -> dict[str, float]:
        values: dict[str, float] = {}
        for item in result:
            metric = item.get("metric", {})
            key = metric.get(label) or metric.get("instance")
            if not key:
                continue
            try:
                values[key] = float(item["value"][1])
            except (KeyError, IndexError, TypeError, ValueError):
                continue
        return values

    def update_remote(self) -> None:
        interval = float(self.config["prometheus_refresh_seconds"])
        if time.monotonic() - self.last_remote_update < interval:
            return
        self.last_remote_update = time.monotonic()

        try:
            up_result = self.prom.query('up{job="node_exporter"}')
            cpu_result = self.prom.query(
                '100 - (avg by (node) (rate(node_cpu_seconds_total{job="node_exporter",mode="idle"}[2m])) * 100)'
            )
            ram_result = self.prom.query(
                '100 * (1 - (node_memory_MemAvailable_bytes{job="node_exporter"} / node_memory_MemTotal_bytes{job="node_exporter"}))'
            )
            disk_result = self.prom.query(
                '100 * (1 - (node_filesystem_avail_bytes{job="node_exporter",mountpoint="/",fstype!~"tmpfs|overlay|squashfs"} / node_filesystem_size_bytes{job="node_exporter",mountpoint="/",fstype!~"tmpfs|overlay|squashfs"}))'
            )
            uptime_result = self.prom.query(
                'time() - node_boot_time_seconds{job="node_exporter"}'
            )
            temp_result = self.prom.query(
                'max by (node) (node_hwmon_temp_celsius{job="node_exporter",chip=~"platform_coretemp_0|thermal_thermal_zone0"})'
            )

            cpu = self._result_map(cpu_result)
            ram = self._result_map(ram_result)
            disk = self._result_map(disk_result)
            uptime = self._result_map(uptime_result)
            temp = self._result_map(temp_result)

            nodes: dict[str, dict[str, Any]] = {}
            for item in up_result:
                metric = item.get("metric", {})
                name = metric.get("node") or metric.get("instance", "unknown")
                try:
                    online = float(item["value"][1]) == 1.0
                except (KeyError, IndexError, TypeError, ValueError):
                    online = False
                nodes[name] = {
                    "name": name,
                    "role": metric.get("role", ""),
                    "instance": metric.get("instance", ""),
                    "online": online,
                    "cpu": cpu.get(name),
                    "ram": ram.get(name),
                    "disk": disk.get(name),
                    "uptime": uptime.get(name),
                    "temp": temp.get(name),
                }

            self.remote = dict(sorted(nodes.items()))
            self.prometheus_ok = True
            self.prometheus_checked = True
            self.last_prometheus_error = ""
        except Exception as exc:
            self.prometheus_ok = False
            self.prometheus_checked = True
            self.last_prometheus_error = str(exc)[:80]

    def local_stats(self) -> dict[str, Any]:
        cpu = psutil.cpu_percent(interval=None)
        ram = psutil.virtual_memory().percent
        disk = psutil.disk_usage("/").percent
        uptime = max(0.0, time.time() - psutil.boot_time())
        temp = None
        for path in (
            "/sys/class/thermal/thermal_zone0/temp",
            "/sys/class/hwmon/hwmon0/temp1_input",
        ):
            try:
                value = float(Path(path).read_text().strip())
                temp = value / 1000.0 if value > 200 else value
                break
            except (OSError, ValueError):
                continue

        now = time.monotonic()
        counters = psutil.net_io_counters()
        elapsed = max(0.1, now - self.previous_net_time)
        self.net_rx_rate = (counters.bytes_recv - self.previous_net.bytes_recv) / elapsed
        self.net_tx_rate = (counters.bytes_sent - self.previous_net.bytes_sent) / elapsed
        self.previous_net = counters
        self.previous_net_time = now

        return {
            "cpu": cpu,
            "ram": ram,
            "disk": disk,
            "uptime": uptime,
            "temp": temp,
        }

    def update_warnings(self, local: dict[str, Any]) -> None:
        thresholds = self.config["thresholds"]
        current: dict[str, tuple[str, str]] = {}

        def add_percent_warning(
            warning_key: str,
            label: str,
            metric: str,
            value: float | None,
        ) -> None:
            if value is None:
                return
            warning_limit = float(thresholds[f"{metric}_warning"])
            critical_limit = float(thresholds[f"{metric}_critical"])
            if value >= warning_limit:
                severity = "critical" if value >= critical_limit else "warning"
                current[warning_key] = (f"{label} {value:.0f}%", severity)

        def add_temp_warning(
            warning_key: str,
            label: str,
            value: float | None,
        ) -> None:
            if value is None:
                return
            if value >= float(thresholds["temp_warning"]):
                severity = (
                    "critical"
                    if value >= float(thresholds["temp_critical"])
                    else "warning"
                )
                current[warning_key] = (f"{label} {value:.0f}C", severity)

        add_temp_warning("local_temp", "PI TEMP", local.get("temp"))
        add_percent_warning("local_cpu", "PI CPU", "cpu", local.get("cpu"))
        add_percent_warning("local_ram", "PI RAM", "ram", local.get("ram"))
        add_percent_warning("local_disk", "PI DISK", "disk", local.get("disk"))

        if self.tailscale_checked and not self.tailscale_connected:
            current["tailscale"] = ("TAILSCALE OFFLINE", "critical")

        if self.prometheus_checked and not self.prometheus_ok:
            current["prometheus"] = ("PROMETHEUS OFFLINE", "critical")

        for name, node in self.remote.items():
            node_name = name.upper()[:9]
            if not node.get("online"):
                current[f"node_down:{name}"] = (
                    f"{node_name} OFFLINE",
                    "critical",
                )
                continue

            add_temp_warning(
                f"node_temp:{name}",
                f"{node_name} TEMP",
                node.get("temp"),
            )
            add_percent_warning(
                f"node_cpu:{name}",
                f"{node_name} CPU",
                "cpu",
                node.get("cpu"),
            )
            add_percent_warning(
                f"node_ram:{name}",
                f"{node_name} RAM",
                "ram",
                node.get("ram"),
            )
            add_percent_warning(
                f"node_disk:{name}",
                f"{node_name} DISK",
                "disk",
                node.get("disk"),
            )

        # WarningStore preserves acknowledgement while the condition remains
        # active. It re-arms only after the condition clears and later returns.
        self.warnings.sync(current)

    @staticmethod
    def fmt_uptime(seconds: float | None) -> str:
        if seconds is None:
            return "--"
        minutes = int(seconds // 60)
        days, minutes = divmod(minutes, 1440)
        hours, minutes = divmod(minutes, 60)
        if days:
            return f"{days}D {hours:02}H"
        return f"{hours:02}H {minutes:02}M"

    @staticmethod
    def fmt_rate(value: float) -> str:
        if value >= 1024 * 1024:
            return f"{value / (1024 * 1024):.1f}M"
        if value >= 1024:
            return f"{value / 1024:.0f}K"
        return f"{value:.0f}B"

    @staticmethod
    def ip_address() -> str:
        preferred = ("eth0", "end0", "wlan0", "wlan1")
        interfaces = psutil.net_if_addrs()
        for name in preferred:
            for address in interfaces.get(name, []):
                if address.family == socket.AF_INET and not address.address.startswith("127."):
                    return address.address
        for name, addresses in interfaces.items():
            if name == "tailscale0":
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
        return "CONNECTING"

    def _header(self, draw: ImageDraw.ImageDraw, title: str) -> None:
        p = self.palette
        draw.rectangle((0, 0, WIDTH - 1, 17), fill=p.panel)
        draw.line((0, 17, WIDTH - 1, 17), fill=p.grid)
        draw.polygon([(0, 0), (15, 0), (10, 5), (0, 5)], fill=p.accent)
        draw.text((5, 6), title[:13], font=self.fonts["bold"], fill=p.text)
        clock = datetime.now().strftime("%H:%M")
        box = draw.textbbox((0, 0), clock, font=self.fonts["small"])
        draw.text((WIDTH - (box[2] - box[0]) - 4, 6), clock, font=self.fonts["small"], fill=p.dim)

    def _footer(self, draw: ImageDraw.ImageDraw, index: int, total: int) -> None:
        p = self.palette
        draw.line((0, 147, WIDTH - 1, 147), fill=p.grid)
        warning_count = len(self.warnings.active(include_acknowledged=False))
        status = "OK" if warning_count == 0 else f"!{warning_count}"
        status_color = p.ok if warning_count == 0 else p.warning
        draw.text((4, 150), status, font=self.fonts["small"], fill=status_color)
        dots_x = 50
        shown = min(total, 10)
        for i in range(shown):
            x = dots_x + i * 7
            fill = p.accent if i == min(index, shown - 1) else p.grid
            draw.ellipse((x, 152, x + 3, 155), fill=fill)

    def gauge(
        self,
        draw: ImageDraw.ImageDraw,
        center: tuple[int, int],
        radius: int,
        value: float | None,
        label: str,
        suffix: str = "%",
        maximum: float = 100.0,
    ) -> None:
        p = self.palette
        x, y = center
        box = (x - radius, y - radius, x + radius, y + radius)
        draw.arc(box, 135, 405, fill=p.grid, width=4)

        numeric = 0.0 if value is None else max(0.0, min(maximum, value))
        ratio = numeric / maximum if maximum else 0.0
        end = 135 + 270 * ratio

        color = p.accent
        if suffix == "C":
            if numeric >= self.config["thresholds"]["temp_critical"]:
                color = p.critical
            elif numeric >= self.config["thresholds"]["temp_warning"]:
                color = p.warning
        else:
            if numeric >= 90:
                color = p.critical
            elif numeric >= 75:
                color = p.warning

        if value is not None and ratio > 0:
            draw.arc(box, 135, end, fill=color, width=4)

        for angle in (135, 202.5, 270, 337.5, 405):
            rad = math.radians(angle)
            x1 = x + int(math.cos(rad) * (radius - 2))
            y1 = y + int(math.sin(rad) * (radius - 2))
            x2 = x + int(math.cos(rad) * (radius - 5))
            y2 = y + int(math.sin(rad) * (radius - 5))
            draw.line((x1, y1, x2, y2), fill=p.dim)

        if value is None:
            text = "--"
        elif suffix == "%":
            text = f"{value:.0f}"
        else:
            text = f"{value:.0f}{suffix}"

        bbox = draw.textbbox((0, 0), text, font=self.fonts["number"])
        draw.text(
            (x - (bbox[2] - bbox[0]) // 2, y - 8),
            text,
            font=self.fonts["number"],
            fill=p.text,
        )
        label_box = draw.textbbox((0, 0), label, font=self.fonts["tiny"])
        draw.text(
            (x - (label_box[2] - label_box[0]) // 2, y + 9),
            label,
            font=self.fonts["tiny"],
            fill=p.dim,
        )

    def render_overview(self, draw: ImageDraw.ImageDraw, local: dict[str, Any]) -> None:
        p = self.palette
        self._header(draw, "LOKI PANEL")
        draw.text((6, 25), socket.gethostname().upper()[:16], font=self.fonts["large"], fill=p.text)
        draw.text((7, 47), self.ip_address(), font=self.fonts["body"], fill=p.blue)
        draw.text((7, 60), self.tailscale_ip(), font=self.fonts["body"], fill=p.accent)

        online = sum(1 for node in self.remote.values() if node.get("online"))
        total = len(self.remote)
        draw.rectangle((6, 79, 121, 119), outline=p.grid, width=1)
        draw.polygon([(6, 79), (21, 79), (16, 84), (6, 84)], fill=p.accent)
        draw.text((12, 88), f"RACK {online}/{total} ONLINE", font=self.fonts["bold"], fill=p.text)
        if not self.prometheus_checked:
            prom, prom_color = "RACK LINK CONNECT", p.warning
        elif self.prometheus_ok:
            prom, prom_color = "PROMETHEUS READY", p.ok
        else:
            prom, prom_color = "PROMETHEUS LOST", p.critical
        draw.text((12, 104), prom, font=self.fonts["small"], fill=prom_color)
        draw.text((7, 129), f"UP {self.fmt_uptime(local['uptime'])}", font=self.fonts["small"], fill=p.dim)

    def render_local(self, draw: ImageDraw.ImageDraw, local: dict[str, Any]) -> None:
        self._header(draw, "RASPBERRY")
        self.gauge(draw, (34, 51), 24, local["cpu"], "CPU")
        self.gauge(draw, (94, 51), 24, local["ram"], "RAM")
        self.gauge(draw, (34, 111), 24, local["temp"], "TEMP", "C", 90.0)
        self.gauge(draw, (94, 111), 24, local["disk"], "DISK")

    def render_network(self, draw: ImageDraw.ImageDraw, local: dict[str, Any]) -> None:
        p = self.palette
        self._header(draw, "NETWORK")
        entries = [
            ("LAN", self.ip_address(), p.blue),
            ("TAIL", self.tailscale_ip(), p.accent),
            (
                "PROM",
                "CONNECT" if not self.prometheus_checked else ("READY" if self.prometheus_ok else "OFFLINE"),
                p.warning if not self.prometheus_checked else (p.ok if self.prometheus_ok else p.critical),
            ),
            ("RX", self.fmt_rate(self.net_rx_rate) + "/s", p.text),
            ("TX", self.fmt_rate(self.net_tx_rate) + "/s", p.text),
        ]
        y = 28
        for label, value, color in entries:
            draw.text((7, y), label, font=self.fonts["small"], fill=p.dim)
            draw.text((39, y), value[:16], font=self.fonts["body"], fill=color)
            draw.line((7, y + 13, 121, y + 13), fill=p.grid)
            y += 22

    def render_terminal(self, draw: ImageDraw.ImageDraw) -> None:
        p = self.palette
        self._header(draw, "TERMINAL")
        path = Path(self.config["terminal_file"])
        try:
            lines = path.read_text(errors="replace").splitlines()[-13:]
        except OSError:
            lines = ["No terminal feed.", "", f"Write lines to:", str(path)]
        y = 22
        for line in lines:
            draw.text((3, y), line[:25], font=self.fonts["tiny"], fill=p.text)
            y += 9

    def render_warnings(self, draw: ImageDraw.ImageDraw) -> None:
        p = self.palette
        self._header(draw, "WARNINGS")
        warnings = self.warnings.active(include_acknowledged=False)
        if not warnings:
            draw.ellipse((44, 43, 84, 83), outline=p.ok, width=4)
            draw.line((54, 64, 63, 73), fill=p.ok, width=3)
            draw.line((63, 73, 77, 54), fill=p.ok, width=3)
            draw.text((25, 95), "SYSTEMS NOMINAL", font=self.fonts["bold"], fill=p.ok)
            return

        y = 24
        for warning in warnings[:8]:
            color = p.critical if warning["severity"] == "critical" else p.warning
            draw.rectangle((4, y + 1, 8, y + 6), fill=color)
            draw.text(
                (12, y),
                warning["message"][:21],
                font=self.fonts["small"],
                fill=color,
            )
            y += 15

        draw.text((5, 132), "HOLD 3S: ACK ALL", font=self.fonts["tiny"], fill=p.dim)

    def render_rack(self, draw: ImageDraw.ImageDraw) -> None:
        p = self.palette
        self._header(draw, "RACK STATUS")
        nodes = list(self.remote.values())
        if not nodes:
            draw.text((17, 70), "NO NODE DATA", font=self.fonts["bold"], fill=p.warning)
            return
        y = 24
        for node in nodes[:9]:
            status_color = p.ok if node["online"] else p.critical
            draw.ellipse((5, y + 2, 10, y + 7), fill=status_color)
            name = node["name"].upper()[:9]
            draw.text((14, y), name, font=self.fonts["small"], fill=p.text)
            if node["online"]:
                cpu = "--" if node["cpu"] is None else f"{node['cpu']:.0f}%"
                temp = "--" if node["temp"] is None else f"{node['temp']:.0f}C"
                right = f"{cpu:>3} {temp:>3}"
            else:
                right = "OFFLINE"
            box = draw.textbbox((0, 0), right, font=self.fonts["tiny"])
            draw.text((123 - (box[2] - box[0]), y + 1), right, font=self.fonts["tiny"], fill=status_color)
            y += 13

    def render_node(self, draw: ImageDraw.ImageDraw, node: dict[str, Any]) -> None:
        p = self.palette
        self._header(draw, node["name"].upper())
        if not node["online"]:
            draw.line((30, 48, 98, 116), fill=p.critical, width=5)
            draw.line((98, 48, 30, 116), fill=p.critical, width=5)
            draw.text((28, 124), "NODE OFFLINE", font=self.fonts["bold"], fill=p.critical)
            return
        self.gauge(draw, (34, 51), 24, node["cpu"], "CPU")
        self.gauge(draw, (94, 51), 24, node["ram"], "RAM")
        self.gauge(draw, (34, 111), 24, node["temp"], "TEMP", "C", 90.0)
        self.gauge(draw, (94, 111), 24, node["disk"], "DISK")

    def _render_alert_overlay(self, draw: ImageDraw.ImageDraw) -> None:
        """Show current alarm text on every page until it is acknowledged."""
        p = self.palette

        if time.monotonic() < self.ack_message_until:
            draw.rectangle((2, 119, 125, 146), fill=p.panel, outline=p.ok)
            draw.text((8, 125), "ALERTS ACKNOWLEDGED", font=self.fonts["small"], fill=p.ok)
            draw.text((15, 136), "MONITORING CONTINUES", font=self.fonts["tiny"], fill=p.dim)
            return

        # The dedicated warning page already contains the full list.
        if self.page == 4:
            return

        warnings = self.warnings.active(include_acknowledged=False)
        if not warnings:
            return

        warning = warnings[0]
        color = p.critical if warning["severity"] == "critical" else p.warning
        draw.rectangle((2, 118, 125, 146), fill=p.panel, outline=color)
        draw.rectangle((5, 122, 9, 142), fill=color)
        draw.text((14, 121), "SYSTEM WARNING", font=self.fonts["tiny"], fill=color)
        draw.text((14, 133), warning["message"][:20], font=self.fonts["small"], fill=p.text)

    def render(self, local: dict[str, Any]) -> Image.Image:
        p = self.palette
        image = Image.new("RGB", (WIDTH, HEIGHT), p.bg)
        draw = ImageDraw.Draw(image)

        total = self.total_pages()
        if self.page >= total:
            self.page = 0

        if self.page == 0:
            self.render_overview(draw, local)
        elif self.page == 1:
            self.render_local(draw, local)
        elif self.page == 2:
            self.render_network(draw, local)
        elif self.page == 3:
            self.render_terminal(draw)
        elif self.page == 4:
            self.render_warnings(draw)
        elif self.page == 5:
            self.render_rack(draw)
        else:
            node_index = self.page - len(self.PAGE_NAMES)
            nodes = list(self.remote.values())
            if 0 <= node_index < len(nodes):
                self.render_node(draw, nodes[node_index])
            else:
                self.page = 0
                self.render_overview(draw, local)

        self._render_alert_overlay(draw)
        self._footer(draw, self.page, total)
        return image

    def _remote_worker(self) -> None:
        while not self.stop_event.is_set():
            self.update_remote()
            self.stop_event.wait(1.0)

    def run(self) -> None:
        workers: list[threading.Thread] = []
        try:
            # Prepare the first real frame before the logo so the hand-off is
            # a cross-fade rather than a flash to black or an empty screen.
            local = self.local_stats()
            self.update_warnings(local)
            first_frame = self.render(local)
            self._boot_animation(first_frame)

            api_config = self.config.get("control_api") or {}
            if bool(api_config.get("enabled", False)):
                if ControlAPI is None:
                    print("Control API module is unavailable", flush=True)
                else:
                    try:
                        self.control_api = ControlAPI(self, self.config)
                        self.control_api.start()
                    except Exception as exc:
                        self.control_api = None
                        print(f"Control API failed to start: {exc}", flush=True)

            workers = [
                threading.Thread(
                    target=self._remote_worker,
                    name="rackpanel-prometheus",
                    daemon=True,
                ),
                threading.Thread(
                    target=self._tailscale_worker,
                    name="rackpanel-tailscale",
                    daemon=True,
                ),
                threading.Thread(
                    target=self._io_worker,
                    name="rackpanel-disk-io",
                    daemon=True,
                ),
            ]
            for worker in workers:
                worker.start()

            # Render immediately from local data; networking starts in background.
            while True:
                local = self.local_stats()
                self.update_warnings(local)
                self._runtime_leds()
                image = self.render(local)
                assert self.fb is not None
                self.fb.show(image)
                time.sleep(float(self.config["frame_interval_seconds"]))
        finally:
            self.stop_event.set()
            if self.control_api is not None:
                self.control_api.close()
            for worker in workers:
                worker.join(timeout=2.0)
            self._all_leds(False)
            if self.button is not None:
                self.button.close()
            for led in self.leds:
                led.close()
            if self.fb is not None:
                self.fb.close()

    def create_preview(self, destination: Path) -> None:
        self.prometheus_ok = True
        self.prometheus_checked = True
        self.remote = {
            "idun": {
                "name": "idun", "role": "Testing-node", "instance": "",
                "online": True, "cpu": 36.0, "ram": 58.0,
                "disk": 42.0, "uptime": 98600, "temp": 47.0,
            },
            "mimir": {
                "name": "mimir", "role": "Memory", "instance": "",
                "online": True, "cpu": 18.0, "ram": 71.0,
                "disk": 64.0, "uptime": 205000, "temp": 35.0,
            },
            "oden": {
                "name": "oden", "role": "Compute", "instance": "",
                "online": False, "cpu": None, "ram": None,
                "disk": None, "uptime": None, "temp": None,
            },
        }
        local = {"cpu": 42.0, "ram": 61.0, "disk": 37.0, "uptime": 224000, "temp": 54.0}
        self.page = 1
        self.render(local).resize((512, 640), Image.Resampling.NEAREST).save(destination)


def load_config(path: Path) -> dict[str, Any]:
    with path.open() as handle:
        return json.load(handle)


def main() -> None:
    parser = argparse.ArgumentParser(description="Loki Raspberry Pi rack panel")
    parser.add_argument(
        "--config",
        default="/opt/rackpanel/config.json",
        help="Path to config.json",
    )
    parser.add_argument(
        "--preview",
        metavar="PNG",
        help="Create a preview PNG instead of using GPIO/framebuffer",
    )
    args = parser.parse_args()

    config = load_config(Path(args.config))
    panel = RackPanel(config, preview=bool(args.preview))
    if args.preview:
        panel.create_preview(Path(args.preview))
    else:
        panel.run()


if __name__ == "__main__":
    main()
