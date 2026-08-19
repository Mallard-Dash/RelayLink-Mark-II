#!/usr/bin/env python3
"""Authenticated localhost control API for RelayLink Mark-II V2."""
from __future__ import annotations

import json
import os
import secrets
import socket
import threading
import time
import urllib.parse
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import psutil

from relaylink_core import LED_ROLES


API_VERSION = "2"


class APIRequestError(Exception):
    def __init__(self, status: int, message: str) -> None:
        super().__init__(message)
        self.status = status
        self.message = message


class ControlAPI:
    def __init__(self, panel: Any, config: dict[str, Any]) -> None:
        self.panel = panel
        api = config.get("control_api", {})
        self.host = str(api.get("host", "127.0.0.1"))
        self.port = int(api.get("port", 8765))
        self.token = str(api.get("token", "")).strip()
        if not self.token:
            raise RuntimeError("control_api.token is empty")
        self.server: ThreadingHTTPServer | None = None
        self.thread: threading.Thread | None = None

    def start(self) -> None:
        self.server = ThreadingHTTPServer((self.host, self.port), self._handler_class())
        self.server.daemon_threads = True
        self.thread = threading.Thread(
            target=self.server.serve_forever,
            name="relaylink-control-api",
            daemon=True,
        )
        self.thread.start()
        print(f"Control API listening on {self.host}:{self.port}", flush=True)

    def close(self) -> None:
        if self.server is not None:
            self.server.shutdown()
            self.server.server_close()
        if self.thread is not None:
            self.thread.join(timeout=2.0)

    def _handler_class(self):
        api = self

        class Handler(BaseHTTPRequestHandler):
            server_version = "RelayLinkControl/" + API_VERSION

            def log_message(self, format_string: str, *args: Any) -> None:
                return

            def send_json(self, status: int, payload: Any) -> None:
                body = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode()
                self.send_response(status)
                self.send_header("Content-Type", "application/json; charset=utf-8")
                self.send_header("Content-Length", str(len(body)))
                self.send_header("Cache-Control", "no-store")
                self.send_header("X-Content-Type-Options", "nosniff")
                self.end_headers()
                self.wfile.write(body)

            def authorized(self) -> bool:
                expected = "Bearer " + api.token
                return secrets.compare_digest(self.headers.get("Authorization", ""), expected)

            def body(self) -> dict[str, Any]:
                try:
                    length = int(self.headers.get("Content-Length", "0"))
                except ValueError as exc:
                    raise APIRequestError(400, "invalid content length") from exc
                if not 0 <= length <= 16_384:
                    raise APIRequestError(413, "request body too large")
                try:
                    value = json.loads(self.rfile.read(length)) if length else {}
                except (UnicodeDecodeError, json.JSONDecodeError) as exc:
                    raise APIRequestError(400, "invalid JSON body") from exc
                if not isinstance(value, dict):
                    raise APIRequestError(400, "JSON body must be an object")
                return value

            def do_GET(self) -> None:
                if not self.authorized():
                    self.send_json(401, {"error": "unauthorized"})
                    return
                path = urllib.parse.urlparse(self.path).path
                try:
                    if path == "/api/v1/status":
                        self.send_json(200, api.status())
                    elif path == "/api/v1/checks":
                        self.send_json(200, api.system_checks())
                    elif path == "/api/v1":
                        self.send_json(200, {"name": "RelayLink Mark-II V2", "api_version": API_VERSION})
                    else:
                        self.send_json(404, {"error": "not found"})
                except Exception as exc:
                    self.send_json(500, {"error": str(exc)})

            def do_POST(self) -> None:
                if not self.authorized():
                    self.send_json(401, {"error": "unauthorized"})
                    return
                path = urllib.parse.urlparse(self.path).path
                try:
                    payload = self.body()
                    if path == "/api/v1/led-test":
                        self.send_json(202, api.start_led_test(payload))
                    elif path == "/api/v1/page":
                        self.send_json(200, api.set_page(payload))
                    elif path == "/api/v1/acknowledge":
                        api.panel.acknowledge_warnings()
                        self.send_json(200, {"ok": True})
                    elif path == "/api/v1/checks/run":
                        self.send_json(200, api.system_checks())
                    else:
                        self.send_json(404, {"error": "not found"})
                except APIRequestError as exc:
                    self.send_json(exc.status, {"error": exc.message})
                except Exception as exc:
                    self.send_json(500, {"error": str(exc)})

        return Handler

    def _led_snapshot(self) -> dict[str, Any]:
        levels = self.panel.led_controller.last_levels
        return {
            role: {
                "configured": int(bool(self.panel.led_pairs.get(role))),
                "channels": [bool(levels.get(role, False))],
                "pattern": self.panel.led_controller.current_patterns()[role].value,
            }
            for role in LED_ROLES
        }

    @staticmethod
    def _temperature() -> float | None:
        for path in ("/sys/class/thermal/thermal_zone0/temp", "/sys/class/hwmon/hwmon0/temp1_input"):
            try:
                value = float(Path(path).read_text().strip())
                return value / 1000 if value > 200 else value
            except (OSError, ValueError):
                continue
        return None

    def status(self) -> dict[str, Any]:
        memory = psutil.virtual_memory()
        swap = psutil.swap_memory()
        disk = psutil.disk_usage("/")
        warnings = self.panel.warnings.active(include_acknowledged=True)
        page = int(self.panel.page)
        controller = self.panel.led_controller
        display = self.panel.fb
        hdmi_paths = list(display.hdmi.sinks) if display is not None else []
        keyboard = self.panel.keyboard
        terminal = self.panel.terminal
        page_name = "TERMINAL MODE" if self.panel.terminal_mode else self.panel.PAGE_NAMES[page]
        return {
            "device": {
                "name": "RelayLink Mark-II V2",
                "hostname": socket.gethostname(),
                "time": datetime.now(timezone.utc).isoformat(),
                "uptime_seconds": max(0.0, time.time() - psutil.boot_time()),
            },
            "health": {
                "cpu_percent": psutil.cpu_percent(interval=None),
                "ram_percent": memory.percent,
                "swap_percent": swap.percent,
                "disk_percent": disk.percent,
                "temperature_c": self._temperature(),
                "fan_monitored": bool(self.panel.fan_monitored),
                "fan_ok": self.panel.fan_ok,
            },
            "network": {
                "internet": {
                    "online": bool(self.panel.internet_online),
                    "latency_ms": self.panel.internet_latency_ms,
                    "checked": bool(self.panel.internet_checked),
                },
                "lan": {
                    "online": bool(self.panel.lan_online),
                    "interface": self.panel.interface_name,
                    "ip": self.panel.ip_address(),
                },
                "tailscale": {
                    "online": bool(self.panel.tailscale_connected),
                    "checked": bool(self.panel.tailscale_checked),
                    "ip": self.panel.tailscale_ip(),
                },
                "prometheus": {
                    "online": bool(self.panel.prometheus_ok),
                    "checked": bool(self.panel.prometheus_checked),
                    "error": self.panel.last_prometheus_error,
                },
            },
            "panel": {
                "page": page,
                "page_name": page_name,
                "display_mode": self.panel.display_mode,
                "tft_owner": display is not None,
                "hdmi_outputs": hdmi_paths,
                "keyboard_available": bool(keyboard and keyboard.available),
                "keyboards_attached": len(keyboard.devices) if keyboard else 0,
                "terminal_geometry": (
                    {"columns": terminal.columns, "rows": terminal.rows}
                    if terminal is not None else None
                ),
                "page_count": self.panel.total_pages(),
                "theme": self.panel.theme_name,
                "sound": {
                    "enabled": self.panel.sound_enabled,
                    "available": self.panel.sound.available,
                },
                "leds": self._led_snapshot(),
                "hardware_test": {
                    "active": controller.test_active,
                    "label": controller.test_label,
                },
            },
            "nodes": list(self.panel.remote.values()),
            "warnings": {
                "active": len(warnings),
                "unacknowledged": sum(not item["acknowledged"] for item in warnings),
                "items": warnings[:20],
            },
        }

    @staticmethod
    def _check(identifier: str, label: str, ok: bool, detail: str, optional: bool = False) -> dict[str, Any]:
        return {
            "id": identifier,
            "label": label,
            "status": "ok" if ok else ("warning" if optional else "error"),
            "detail": detail,
        }

    def system_checks(self) -> dict[str, Any]:
        status = self.status()
        leds = status["panel"]["leds"]
        temp = status["health"]["temperature_c"]
        threshold = float(self.panel.config["thresholds"]["pi_temp_warning"])
        framebuffer = str(self.panel.config.get("framebuffer", "/dev/fb0"))
        bindings = []
        for path in Path("/sys/class/vtconsole").glob("vtcon*/bind"):
            try:
                name = path.with_name("name").read_text().strip().lower()
                if "frame buffer" in name or "framebuffer" in name:
                    bindings.append(path.read_text().strip())
            except OSError:
                pass
        fbcon_detached = not bindings or all(value == "0" for value in bindings)
        keyboard = self.panel.keyboard
        hdmi_connected = bool(self.panel.fb and self.panel.fb.hdmi.sinks)
        checks = [
            self._check("framebuffer", "Display framebuffer", os.path.exists(framebuffer) and os.access(framebuffer, os.W_OK), framebuffer),
            self._check("display_owner", "Exclusive display owner", self.panel.fb is not None and fbcon_detached, "fbcon detached and application lock held" if fbcon_detached else "fbcon is still bound"),
            self._check("display_rotation", "Display rotation", int(self.panel.config.get("display_rotation", 0)) == 180, f"{self.panel.config.get('display_rotation', 0)} degrees"),
            self._check("encoder", "Rotary encoder", self.panel.encoder is not None, "CLK/DT/SW configured"),
            self._check("led_outputs", "Six LED outputs", all(item["configured"] == 1 for item in leds.values()), ", ".join(f"{role.upper()} {item['configured']}/1" for role, item in leds.items())),
            self._check("piezo", "Piezo output", self.panel.sound.available, f"GPIO{self.panel.config.get('piezo_gpio', 19)}"),
            self._check("internet", "Internet connection", bool(status["network"]["internet"]["online"]), str(status["network"]["internet"].get("latency_ms") or "offline")),
            self._check("prometheus", "Rack telemetry", bool(status["network"]["prometheus"]["online"]), status["network"]["prometheus"]["error"] or "connected", True),
            self._check("temperature", "CPU temperature", temp is None or temp < threshold, "sensor unavailable" if temp is None else f"{temp:.1f} C", temp is None),
            self._check("keyboard", "USB keyboard", bool(keyboard and keyboard.available and keyboard.devices), "attached" if keyboard and keyboard.devices else "not attached", True),
            self._check("hdmi", "HDMI mirror", hdmi_connected, "connected" if hdmi_connected else "not connected", True),
            self._check("fan", "Fan feedback", bool(self.panel.fan_monitored) and self.panel.fan_ok is not False, "not monitored" if not self.panel.fan_monitored else str(self.panel.fan_ok), not self.panel.fan_monitored),
        ]
        return {
            "checked_at": datetime.now(timezone.utc).isoformat(),
            "summary": {
                "ok": sum(item["status"] == "ok" for item in checks),
                "warning": sum(item["status"] == "warning" for item in checks),
                "error": sum(item["status"] == "error" for item in checks),
            },
            "checks": checks,
        }

    def set_page(self, payload: dict[str, Any]) -> dict[str, Any]:
        requested = payload.get("page")
        if isinstance(requested, str):
            normalized = requested.strip().upper()
            aliases = {"LOCAL": "RASPBERRY PI", "RACK": "RACK NODES"}
            normalized = aliases.get(normalized, normalized)
            try:
                page = self.panel.PAGE_NAMES.index(normalized)
            except ValueError as exc:
                raise APIRequestError(400, "unknown page") from exc
        elif isinstance(requested, int) and not isinstance(requested, bool):
            page = requested
        else:
            raise APIRequestError(400, "page must be a name or number")
        if not 0 <= page < self.panel.total_pages():
            raise APIRequestError(400, "page is out of range")
        with self.panel.page_lock:
            self.panel.page = page
        return {"ok": True, "page": page}

    def start_led_test(self, payload: dict[str, Any]) -> dict[str, Any]:
        role = str(payload.get("role", "")).strip().lower()
        aliases = {"pwr": "power", "i/o": "io"}
        role = aliases.get(role, role)
        if role != "all" and role not in LED_ROLES:
            raise APIRequestError(400, "unknown LED role")
        if not self.panel.led_controller.start_test(role):
            raise APIRequestError(409, "another hardware test is active")
        return {"ok": True, "test": self.panel.led_controller.test_label}
