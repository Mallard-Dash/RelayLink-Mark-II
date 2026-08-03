#!/usr/bin/env python3
from __future__ import annotations

import argparse
import atexit
import json
import os
import re
import shutil
import socket
import subprocess
import threading
import time
import urllib.error
import urllib.request
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any


APP_NAME = "RelayLink Mark II Control"
DEFAULT_PORT = 8877
REMOTE_API_PORT = 8765
STATIC_DIR = Path(__file__).resolve().parent / "static"
CONFIG_HOME = Path(
    os.environ.get(
        "XDG_CONFIG_HOME",
        Path.home() / ".config",
    )
)
CONFIG_PATH = CONFIG_HOME / "relaylink-control" / "config.json"
SSH_TARGET_PATTERN = re.compile(r"^[A-Za-z0-9_.@:-]+$")


class ControlError(Exception):
    def __init__(self, status: int, message: str) -> None:
        super().__init__(message)
        self.status = status
        self.message = message


class SettingsStore:
    def __init__(self, path: Path) -> None:
        self.path = path
        self.lock = threading.Lock()

    def read(self) -> dict[str, Any]:
        with self.lock:
            if not self.path.is_file():
                return {}
            try:
                payload = json.loads(self.path.read_text())
            except (OSError, json.JSONDecodeError):
                return {}
            return payload if isinstance(payload, dict) else {}

    def write(self, payload: dict[str, Any]) -> None:
        clean = validate_settings(payload)
        with self.lock:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            temporary = self.path.with_suffix(".tmp")
            temporary.write_text(json.dumps(clean, indent=2) + "\n")
            os.chmod(temporary, 0o600)
            temporary.replace(self.path)


def validate_settings(payload: dict[str, Any]) -> dict[str, Any]:
    target = str(payload.get("ssh_target", "")).strip()
    if not target or not SSH_TARGET_PATTERN.fullmatch(target) or target.startswith("-"):
        raise ControlError(
            400,
            "SSH-målet ska vara exempelvis pi@relaylink.local eller pi@100.x.y.z.",
        )

    try:
        ssh_port = int(payload.get("ssh_port", 22))
    except (TypeError, ValueError) as exc:
        raise ControlError(400, "SSH-porten måste vara ett nummer.") from exc
    if not 1 <= ssh_port <= 65535:
        raise ControlError(400, "SSH-porten ligger utanför tillåtet intervall.")

    identity_file = str(payload.get("identity_file", "")).strip()
    if identity_file:
        identity = Path(identity_file).expanduser()
        if not identity.is_file():
            raise ControlError(400, f"SSH-nyckeln finns inte: {identity}")
        identity_file = str(identity.resolve())

    return {
        "ssh_target": target,
        "ssh_port": ssh_port,
        "identity_file": identity_file,
    }


class TunnelManager:
    def __init__(self, settings: SettingsStore) -> None:
        self.settings = settings
        self.lock = threading.Lock()
        self.process: subprocess.Popen[bytes] | None = None
        self.local_port: int | None = None
        self.token = ""
        self.fingerprint = ""

    @staticmethod
    def _free_port() -> int:
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as listener:
            listener.bind(("127.0.0.1", 0))
            return int(listener.getsockname()[1])

    @staticmethod
    def _ssh_base(settings: dict[str, Any]) -> list[str]:
        command = [
            "ssh",
            "-o",
            "BatchMode=yes",
            "-o",
            "ConnectTimeout=6",
            "-o",
            "ServerAliveInterval=15",
            "-o",
            "ServerAliveCountMax=2",
            "-p",
            str(settings["ssh_port"]),
        ]
        if settings.get("identity_file"):
            command.extend(["-i", str(settings["identity_file"])])
        return command

    @staticmethod
    def _fingerprint(settings: dict[str, Any]) -> str:
        return json.dumps(settings, sort_keys=True, separators=(",", ":"))

    def close(self) -> None:
        with self.lock:
            self._close_locked()

    def _close_locked(self) -> None:
        if self.process is not None and self.process.poll() is None:
            self.process.terminate()
            try:
                self.process.wait(timeout=2.0)
            except subprocess.TimeoutExpired:
                self.process.kill()
                self.process.wait(timeout=1.0)
        self.process = None
        self.local_port = None
        self.token = ""
        self.fingerprint = ""

    def reset(self) -> None:
        self.close()

    def _read_remote_token(self, settings: dict[str, Any]) -> str:
        token_reader = (
            "import json\n"
            "from pathlib import Path\n"
            "config=json.loads(Path('/opt/rackpanel/config.json').read_text())\n"
            "print(config['control_api']['token'])\n"
        )
        command = self._ssh_base(settings)
        command.extend([settings["ssh_target"], "python3", "-"])
        try:
            result = subprocess.run(
                command,
                input=token_reader.encode("utf-8"),
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                timeout=10.0,
                check=False,
            )
        except (OSError, subprocess.TimeoutExpired) as exc:
            raise ControlError(502, f"Kunde inte köra SSH: {exc}") from exc
        if result.returncode != 0:
            detail = result.stderr.decode("utf-8", errors="replace").strip()
            raise ControlError(
                502,
                "SSH-anslutningen misslyckades. Kontrollera nyckel och mål. "
                + detail[-240:],
            )
        token = result.stdout.decode("utf-8", errors="replace").strip()
        if len(token) < 20:
            raise ControlError(
                502,
                "RelayLink-enheten saknar en giltig kontrolltoken. Kör one_start_fix.sh på Pi:n.",
            )
        return token

    def ensure(self) -> tuple[int, str]:
        settings = validate_settings(self.settings.read())
        fingerprint = self._fingerprint(settings)
        with self.lock:
            if (
                self.process is not None
                and self.process.poll() is None
                and self.local_port is not None
                and self.token
                and self.fingerprint == fingerprint
            ):
                return self.local_port, self.token

            self._close_locked()
            if shutil.which("ssh") is None:
                raise ControlError(500, "OpenSSH-klienten saknas på datorn.")

            token = self._read_remote_token(settings)
            local_port = self._free_port()
            command = self._ssh_base(settings)
            command.extend(
                [
                    "-o",
                    "ExitOnForwardFailure=yes",
                    "-N",
                    "-L",
                    f"127.0.0.1:{local_port}:127.0.0.1:{REMOTE_API_PORT}",
                    settings["ssh_target"],
                ]
            )
            try:
                process = subprocess.Popen(
                    command,
                    stdin=subprocess.DEVNULL,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                )
            except OSError as exc:
                raise ControlError(502, f"Kunde inte starta SSH-tunneln: {exc}") from exc

            deadline = time.monotonic() + 7.0
            connected = False
            while time.monotonic() < deadline:
                if process.poll() is not None:
                    break
                try:
                    with socket.create_connection(
                        ("127.0.0.1", local_port),
                        timeout=0.25,
                    ):
                        connected = True
                        break
                except OSError:
                    time.sleep(0.1)

            if not connected:
                if process.poll() is None:
                    process.terminate()
                    process.wait(timeout=2.0)
                raise ControlError(
                    502,
                    "SSH-tunneln kunde inte öppnas. Kontrollera att rackpanel kör den senaste versionen.",
                )

            self.process = process
            self.local_port = local_port
            self.token = token
            self.fingerprint = fingerprint
            return local_port, token

    def request(
        self,
        method: str,
        remote_path: str,
        payload: dict[str, Any] | None = None,
    ) -> tuple[int, Any]:
        local_port, token = self.ensure()
        body = None
        headers = {
            "Authorization": "Bearer " + token,
            "Accept": "application/json",
        }
        if payload is not None:
            body = json.dumps(payload).encode("utf-8")
            headers["Content-Type"] = "application/json"
        request = urllib.request.Request(
            f"http://127.0.0.1:{local_port}{remote_path}",
            data=body,
            headers=headers,
            method=method,
        )
        try:
            with urllib.request.urlopen(request, timeout=5.0) as response:
                raw = response.read()
                return response.status, json.loads(raw) if raw else {}
        except urllib.error.HTTPError as exc:
            raw = exc.read()
            try:
                detail = json.loads(raw)
            except json.JSONDecodeError:
                detail = {"error": raw.decode("utf-8", errors="replace")}
            return exc.code, detail
        except (OSError, urllib.error.URLError) as exc:
            self.reset()
            raise ControlError(502, f"RelayLink svarar inte: {exc}") from exc


class LocalControlServer(ThreadingHTTPServer):
    daemon_threads = True

    def __init__(
        self,
        address: tuple[str, int],
        settings: SettingsStore,
        tunnel: TunnelManager,
    ) -> None:
        self.settings = settings
        self.tunnel = tunnel
        super().__init__(address, LocalHandler)


class LocalHandler(BaseHTTPRequestHandler):
    server: LocalControlServer
    server_version = "RelayLinkDesktop/1"

    def log_message(self, format_string: str, *args: Any) -> None:
        return

    def _send_json(self, status: int, payload: Any) -> None:
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        self.end_headers()
        self.wfile.write(body)

    def _read_json(self) -> dict[str, Any]:
        try:
            length = int(self.headers.get("Content-Length", "0"))
        except ValueError as exc:
            raise ControlError(400, "Ogiltig Content-Length.") from exc
        if length < 0 or length > 32_768:
            raise ControlError(413, "För stor förfrågan.")
        if length == 0:
            return {}
        try:
            payload = json.loads(self.rfile.read(length))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise ControlError(400, "Ogiltig JSON.") from exc
        if not isinstance(payload, dict):
            raise ControlError(400, "JSON måste vara ett objekt.")
        return payload

    def _serve_static(self, request_path: str) -> None:
        relative = "index.html" if request_path == "/" else request_path.lstrip("/")
        if relative not in {"index.html", "app.css", "app.js"}:
            self.send_error(404)
            return
        path = STATIC_DIR / relative
        if not path.is_file():
            self.send_error(404)
            return
        content_types = {
            ".html": "text/html; charset=utf-8",
            ".css": "text/css; charset=utf-8",
            ".js": "text/javascript; charset=utf-8",
        }
        body = path.read_bytes()
        self.send_response(200)
        self.send_header("Content-Type", content_types[path.suffix])
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-cache")
        self.send_header(
            "Content-Security-Policy",
            "default-src 'self'; style-src 'self' 'unsafe-inline'; script-src 'self'; connect-src 'self'",
        )
        self.send_header("X-Content-Type-Options", "nosniff")
        self.end_headers()
        self.wfile.write(body)

    @staticmethod
    def _proxy_path(local_path: str) -> str | None:
        routes = {
            "/api/device/status": "/api/v1/status",
            "/api/device/checks": "/api/v1/checks",
            "/api/device/checks/run": "/api/v1/checks/run",
            "/api/device/led-test": "/api/v1/led-test",
            "/api/device/page": "/api/v1/page",
            "/api/device/acknowledge": "/api/v1/acknowledge",
        }
        return routes.get(local_path)

    def do_GET(self) -> None:
        path = self.path.split("?", 1)[0]
        try:
            if path == "/api/settings":
                settings = self.server.settings.read()
                self._send_json(
                    200,
                    {
                        "configured": bool(settings.get("ssh_target")),
                        "ssh_target": settings.get("ssh_target", ""),
                        "ssh_port": settings.get("ssh_port", 22),
                        "identity_file": settings.get("identity_file", ""),
                    },
                )
                return
            remote = self._proxy_path(path)
            if remote is not None:
                status, payload = self.server.tunnel.request("GET", remote)
                self._send_json(status, payload)
                return
            self._serve_static(path)
        except ControlError as exc:
            self._send_json(exc.status, {"error": exc.message})
        except Exception as exc:
            self._send_json(500, {"error": str(exc)})

    def do_POST(self) -> None:
        path = self.path.split("?", 1)[0]
        try:
            payload = self._read_json()
            if path == "/api/settings":
                self.server.settings.write(payload)
                self.server.tunnel.reset()
                status, device = self.server.tunnel.request(
                    "GET",
                    "/api/v1/status",
                )
                if status >= 400:
                    raise ControlError(status, str(device.get("error", "Anslutningen misslyckades.")))
                self._send_json(
                    200,
                    {
                        "ok": True,
                        "device": device.get("device", {}),
                    },
                )
                return

            remote = self._proxy_path(path)
            if remote is None:
                self._send_json(404, {"error": "Hittades inte."})
                return
            status, response = self.server.tunnel.request("POST", remote, payload)
            self._send_json(status, response)
        except ControlError as exc:
            self._send_json(exc.status, {"error": exc.message})
        except Exception as exc:
            self._send_json(500, {"error": str(exc)})


def main() -> None:
    parser = argparse.ArgumentParser(description=APP_NAME)
    parser.add_argument("--port", type=int, default=DEFAULT_PORT)
    parser.add_argument("--no-browser", action="store_true")
    args = parser.parse_args()
    if not 1 <= args.port <= 65535:
        parser.error("--port must be between 1 and 65535")

    settings = SettingsStore(CONFIG_PATH)
    tunnel = TunnelManager(settings)
    server = LocalControlServer(("127.0.0.1", args.port), settings, tunnel)
    atexit.register(tunnel.close)

    url = f"http://127.0.0.1:{args.port}/"
    print(f"{APP_NAME}: {url}", flush=True)
    if not args.no_browser:
        threading.Timer(0.5, webbrowser.open, args=(url,)).start()

    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.shutdown()
        server.server_close()
        tunnel.close()


if __name__ == "__main__":
    main()
