#!/usr/bin/env python3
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


API_VERSION = "1"
LED_ROLES = ("power", "io", "link", "warn")


class APIRequestError(Exception):
    def __init__(self, status: int, message: str) -> None:
        super().__init__(message)
        self.status = status
        self.message = message


class ControlAPI:
    """Authenticated management API for the RelayLink panel process."""

    def __init__(self, panel: Any, config: dict[str, Any]) -> None:
        self.panel = panel
        api_config = config.get("control_api") or {}
        self.host = str(api_config.get("host", "127.0.0.1"))
        self.port = int(api_config.get("port", 8765))
        self.token = str(api_config.get("token", "")).strip()
        if not self.token:
            raise RuntimeError("control_api.token is empty")

        self._server: ThreadingHTTPServer | None = None
        self._thread: threading.Thread | None = None
        self._test_lock = threading.Lock()
        self._state_lock = threading.Lock()
        self._test_state: dict[str, Any] = {
            "active": False,
            "label": "",
            "started_at": None,
        }
        self._internet_lock = threading.Lock()
        self._internet_cache: dict[str, Any] = {
            "online": False,
            "latency_ms": None,
            "checked_at": None,
            "error": "not checked",
        }
        self._internet_cache_time = 0.0

    def start(self) -> None:
        handler = self._handler_class()
        self._server = ThreadingHTTPServer((self.host, self.port), handler)
        self._server.daemon_threads = True
        self._thread = threading.Thread(
            target=self._server.serve_forever,
            name="relaylink-control-api",
            daemon=True,
        )
        self._thread.start()
        print(
            f"Control API listening on {self.host}:{self.port}",
            flush=True,
        )

    def close(self) -> None:
        if self._server is not None:
            self._server.shutdown()
            self._server.server_close()
        if self._thread is not None:
            self._thread.join(timeout=2.0)

    def _handler_class(self):
        api = self

        class Handler(BaseHTTPRequestHandler):
            server_version = "RelayLinkControl/" + API_VERSION

            def log_message(self, format_string: str, *args: Any) -> None:
                return

            def _send_json(self, status: int, payload: Any) -> None:
                body = json.dumps(
                    payload,
                    ensure_ascii=False,
                    separators=(",", ":"),
                ).encode("utf-8")
                self.send_response(status)
                self.send_header("Content-Type", "application/json; charset=utf-8")
                self.send_header("Content-Length", str(len(body)))
                self.send_header("Cache-Control", "no-store")
                self.send_header("X-Content-Type-Options", "nosniff")
                self.end_headers()
                self.wfile.write(body)

            def _authorized(self) -> bool:
                authorization = self.headers.get("Authorization", "")
                expected = "Bearer " + api.token
                return secrets.compare_digest(authorization, expected)

            def _require_auth(self) -> bool:
                if self._authorized():
                    return True
                self._send_json(401, {"error": "unauthorized"})
                return False

            def _json_body(self) -> dict[str, Any]:
                try:
                    length = int(self.headers.get("Content-Length", "0"))
                except ValueError as exc:
                    raise APIRequestError(400, "invalid content length") from exc
                if length < 0 or length > 16_384:
                    raise APIRequestError(413, "request body too large")
                if length == 0:
                    return {}
                try:
                    payload = json.loads(self.rfile.read(length))
                except (UnicodeDecodeError, json.JSONDecodeError) as exc:
                    raise APIRequestError(400, "invalid JSON body") from exc
                if not isinstance(payload, dict):
                    raise APIRequestError(400, "JSON body must be an object")
                return payload

            def do_GET(self) -> None:
                if not self._require_auth():
                    return
                path = urllib.parse.urlparse(self.path).path
                try:
                    if path == "/api/v1/status":
                        self._send_json(200, api.status())
                    elif path == "/api/v1/checks":
                        self._send_json(200, api.system_checks())
                    elif path == "/api/v1":
                        self._send_json(
                            200,
                            {
                                "name": "RelayLink Mark II",
                                "api_version": API_VERSION,
                            },
                        )
                    else:
                        self._send_json(404, {"error": "not found"})
                except APIRequestError as exc:
                    self._send_json(exc.status, {"error": exc.message})
                except Exception as exc:
                    self._send_json(500, {"error": str(exc)})

            def do_POST(self) -> None:
                if not self._require_auth():
                    return
                path = urllib.parse.urlparse(self.path).path
                try:
                    payload = self._json_body()
                    if path == "/api/v1/led-test":
                        result = api.start_led_test(payload)
                        self._send_json(202, result)
                    elif path == "/api/v1/page":
                        self._send_json(200, api.set_page(payload))
                    elif path == "/api/v1/acknowledge":
                        api.panel.warnings.acknowledge_all()
                        api.panel.ack_message_until = time.monotonic() + 1.5
                        self._send_json(200, {"ok": True})
                    elif path == "/api/v1/checks/run":
                        self._send_json(200, api.system_checks(force=True))
                    else:
                        self._send_json(404, {"error": "not found"})
                except APIRequestError as exc:
                    self._send_json(exc.status, {"error": exc.message})
                except Exception as exc:
                    self._send_json(500, {"error": str(exc)})

        return Handler

    @staticmethod
    def _temperature() -> float | None:
        for path in (
            "/sys/class/thermal/thermal_zone0/temp",
            "/sys/class/hwmon/hwmon0/temp1_input",
        ):
            try:
                value = float(Path(path).read_text().strip())
                return value / 1000.0 if value > 200 else value
            except (OSError, ValueError):
                continue
        return None

    def _internet_status(self, force: bool = False) -> dict[str, Any]:
        now = time.monotonic()
        with self._internet_lock:
            if not force and now - self._internet_cache_time < 5.0:
                return dict(self._internet_cache)

            started = time.monotonic()
            online = False
            error = ""
            try:
                socket.getaddrinfo("example.com", 443, type=socket.SOCK_STREAM)
                with socket.create_connection(("1.1.1.1", 443), timeout=1.5):
                    pass
                online = True
            except OSError as exc:
                error = str(exc)[:120]

            latency = round((time.monotonic() - started) * 1000.0, 1)
            self._internet_cache = {
                "online": online,
                "latency_ms": latency if online else None,
                "checked_at": datetime.now(timezone.utc).isoformat(),
                "error": error,
            }
            self._internet_cache_time = time.monotonic()
            return dict(self._internet_cache)

    def _led_snapshot(self) -> dict[str, Any]:
        result: dict[str, Any] = {}
        for role in LED_ROLES:
            pair = self.panel.led_pairs.get(role, [])
            result[role] = {
                "configured": len(pair),
                "channels": [
                    bool(getattr(led, "value", 0.0))
                    for led in pair
                ],
            }
        return result

    def status(self) -> dict[str, Any]:
        memory = psutil.virtual_memory()
        disk = psutil.disk_usage("/")
        temperature = self._temperature()
        warnings = self.panel.warnings.active(include_acknowledged=True)
        unacknowledged = [
            warning
            for warning in warnings
            if not warning["acknowledged"]
        ]
        with self._state_lock:
            test_state = dict(self._test_state)

        page = int(self.panel.page)
        page_names = list(self.panel.PAGE_NAMES)
        if 0 <= page < len(page_names):
            page_name = page_names[page]
        else:
            remote_index = page - len(page_names)
            remote_names = list(self.panel.remote)
            page_name = (
                remote_names[remote_index]
                if 0 <= remote_index < len(remote_names)
                else "UNKNOWN"
            )

        tailscale_ip = self.panel.tailscale_ip()
        return {
            "device": {
                "name": "RelayLink Mark II",
                "hostname": socket.gethostname(),
                "time": datetime.now(timezone.utc).isoformat(),
                "uptime_seconds": max(0.0, time.time() - psutil.boot_time()),
            },
            "health": {
                "cpu_percent": psutil.cpu_percent(interval=None),
                "ram_percent": memory.percent,
                "disk_percent": disk.percent,
                "temperature_c": temperature,
            },
            "network": {
                "internet": self._internet_status(),
                "tailscale": {
                    "online": bool(self.panel.tailscale_connected),
                    "checked": bool(self.panel.tailscale_checked),
                    "ip": tailscale_ip,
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
                "page_count": self.panel.total_pages(),
                "leds": self._led_snapshot(),
                "hardware_test": test_state,
            },
            "warnings": {
                "active": len(warnings),
                "unacknowledged": len(unacknowledged),
                "items": warnings[:10],
            },
        }

    @staticmethod
    def _check(
        check_id: str,
        label: str,
        ok: bool,
        detail: str,
        *,
        optional: bool = False,
    ) -> dict[str, Any]:
        return {
            "id": check_id,
            "label": label,
            "status": "ok" if ok else ("warning" if optional else "error"),
            "detail": detail,
        }

    def system_checks(self, force: bool = False) -> dict[str, Any]:
        status = self.status()
        if force:
            status["network"]["internet"] = self._internet_status(force=True)

        health = status["health"]
        network = status["network"]
        leds = status["panel"]["leds"]
        thresholds = self.panel.config.get("thresholds", {})
        framebuffer_path = self.panel.config.get("framebuffer", "/dev/fb0")

        checks = [
            self._check(
                "framebuffer",
                "Display framebuffer",
                os.path.exists(framebuffer_path) and os.access(framebuffer_path, os.W_OK),
                f"{framebuffer_path} available"
                if os.path.exists(framebuffer_path)
                else f"{framebuffer_path} missing",
            ),
            self._check(
                "led_outputs",
                "Eight LED outputs",
                all(item["configured"] == 2 for item in leds.values()),
                ", ".join(
                    f"{role.upper()} {item['configured']}/2"
                    for role, item in leds.items()
                ),
            ),
            self._check(
                "internet",
                "Internet connection",
                bool(network["internet"]["online"]),
                (
                    f"{network['internet']['latency_ms']} ms"
                    if network["internet"]["online"]
                    else network["internet"]["error"] or "offline"
                ),
            ),
            self._check(
                "tailscale",
                "Tailscale",
                bool(network["tailscale"]["online"]),
                network["tailscale"]["ip"] or "offline",
                optional=True,
            ),
            self._check(
                "prometheus",
                "Prometheus",
                bool(network["prometheus"]["online"]),
                network["prometheus"]["error"] or "connected",
                optional=True,
            ),
            self._check(
                "temperature",
                "CPU temperature",
                health["temperature_c"] is None
                or health["temperature_c"]
                < float(thresholds.get("temp_warning", 70)),
                (
                    f"{health['temperature_c']:.1f} °C"
                    if health["temperature_c"] is not None
                    else "sensor unavailable"
                ),
            ),
            self._check(
                "disk",
                "System disk",
                health["disk_percent"]
                < float(thresholds.get("disk_warning", 85)),
                f"{health['disk_percent']:.1f}% used",
            ),
            self._check(
                "warning_store",
                "Warning database",
                self.panel.warnings.db is not None,
                str(self.panel.config.get("warning_db", "")),
            ),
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
            try:
                page = list(self.panel.PAGE_NAMES).index(normalized)
            except ValueError as exc:
                raise APIRequestError(400, "unknown page") from exc
        elif isinstance(requested, int) and not isinstance(requested, bool):
            page = requested
        else:
            raise APIRequestError(400, "page must be a name or number")

        if page < 0 or page >= self.panel.total_pages():
            raise APIRequestError(400, "page is out of range")
        self.panel.page = page
        return {"ok": True, "page": page}

    def start_led_test(self, payload: dict[str, Any]) -> dict[str, Any]:
        role = str(payload.get("role", "")).strip().lower()
        channel_value = payload.get("channel", 0)
        try:
            duration = float(payload.get("duration", 1.0))
        except (TypeError, ValueError) as exc:
            raise APIRequestError(400, "duration must be a number") from exc
        duration = max(0.2, min(5.0, duration))

        if role != "all" and role not in LED_ROLES:
            raise APIRequestError(400, "unknown LED role")

        if role == "all":
            channel: int | str = "sequence"
            label = "all LEDs"
        elif channel_value == "pair":
            channel = "pair"
            label = f"{role} pair"
        else:
            try:
                channel = int(channel_value)
            except (TypeError, ValueError) as exc:
                raise APIRequestError(400, "channel must be 0, 1, or pair") from exc
            if channel not in (0, 1):
                raise APIRequestError(400, "channel must be 0 or 1")
            pair = self.panel.led_pairs.get(role, [])
            if channel >= len(pair):
                raise APIRequestError(409, f"{role} channel {channel + 1} is not configured")
            label = f"{role} LED {channel + 1}"

        if not self._test_lock.acquire(blocking=False):
            raise APIRequestError(409, "another hardware test is active")

        with self._state_lock:
            self._test_state = {
                "active": True,
                "label": label,
                "started_at": datetime.now(timezone.utc).isoformat(),
            }

        thread = threading.Thread(
            target=self._led_test_worker,
            args=(role, channel, duration),
            name="relaylink-led-test",
            daemon=True,
        )
        thread.start()
        return {"ok": True, "test": label}

    def _led_test_worker(
        self,
        role: str,
        channel: int | str,
        duration: float,
    ) -> None:
        self.panel.hardware_test_active = True
        try:
            self.panel._all_leds(False)
            if role == "all":
                pulse = max(0.2, min(0.7, duration))
                for current_role in LED_ROLES:
                    for led in self.panel.led_pairs.get(current_role, []):
                        led.on()
                        time.sleep(pulse)
                        led.off()
                        time.sleep(0.08)
            elif channel == "pair":
                pair = self.panel.led_pairs.get(role, [])
                for led in pair:
                    led.on()
                time.sleep(duration)
                for led in pair:
                    led.off()
            else:
                led = self.panel.led_pairs[role][channel]
                led.on()
                time.sleep(duration)
                led.off()
        finally:
            self.panel._all_leds(False)
            self.panel.hardware_test_active = False
            try:
                self.panel._runtime_leds()
            except Exception:
                pass
            with self._state_lock:
                self._test_state = {
                    "active": False,
                    "label": "",
                    "started_at": None,
                }
            self._test_lock.release()
