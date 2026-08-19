#!/usr/bin/env python3
"""Real PTY terminal and Linux evdev keyboard input for RelayLink."""
from __future__ import annotations

import codecs
import fcntl
import os
import pwd
import pty
import subprocess
import select
import signal
import struct
import termios
import threading
import time
from pathlib import Path
from typing import Any, Callable

from PIL import Image, ImageDraw, ImageFont

try:
    import pyte
except ImportError:
    pyte = None

try:
    from evdev import InputDevice, ecodes
except ImportError:
    InputDevice = None
    ecodes = None


TERMINAL_THEMES = {
    "relaylink": {
        "black": "#000000",
        "red": "#ff6b65",
        "green": "#62e36f",
        "brown": "#ffb347",
        "blue": "#42bff5",
        "magenta": "#d889ff",
        "cyan": "#44f0e0",
        "white": "#d9f4ee",
        "foreground": "#d9f4ee",
        "background": "#000000",
        "cursor": "#44f0b7",
    },
    "gruvbox": {
        "black": "#282828",
        "red": "#fb4934",
        "green": "#b8bb26",
        "brown": "#fabd2f",
        "blue": "#83a598",
        "magenta": "#d3869b",
        "cyan": "#8ec07c",
        "white": "#ebdbb2",
        "foreground": "#ebdbb2",
        "background": "#000000",
        "cursor": "#fabd2f",
    },
}


def _font(config: dict[str, Any]) -> ImageFont.FreeTypeFont | ImageFont.ImageFont:
    size = max(7, int(config.get("terminal_font_size", 9)))
    for path in (
        "/usr/share/fonts/truetype/dejavu/DejaVuSansMono.ttf",
        "/usr/share/fonts/truetype/liberation2/LiberationMono-Regular.ttf",
    ):
        if Path(path).is_file():
            return ImageFont.truetype(path, size)
    return ImageFont.load_default()


def _terminal_user(configured: str) -> pwd.struct_passwd:
    if configured:
        user = pwd.getpwnam(configured)
        if user.pw_uid == 0:
            raise RuntimeError("terminal_user must not be root")
        return user
    current = pwd.getpwuid(os.getuid())
    if current.pw_uid != 0:
        return current
    candidates = [
        entry
        for entry in pwd.getpwall()
        if entry.pw_uid >= 1000
        and entry.pw_uid < 65534
        and entry.pw_shell not in ("/usr/sbin/nologin", "/bin/false")
    ]
    if not candidates:
        raise RuntimeError("no non-root terminal user is available")
    return sorted(candidates, key=lambda entry: entry.pw_uid)[0]


class PTYTerminal:
    """A full local shell behind a PTY, rendered by pyte."""

    def __init__(self, config: dict[str, Any]) -> None:
        if pyte is None:
            raise RuntimeError("python3-pyte is required for terminal mode")
        self.config = config
        theme = str(config.get("theme", "relaylink")).lower()
        self.colors = TERMINAL_THEMES.get(theme, TERMINAL_THEMES["relaylink"])
        self.background = self.colors["background"]
        self.font = _font(config)
        probe = Image.new("RGB", (16, 16))
        box = ImageDraw.Draw(probe).textbbox((0, 0), "M", font=self.font)
        self.char_width = max(4, box[2] - box[0])
        self.line_height = max(8, box[3] - box[1] + 2)
        margin = max(1, int(config.get("terminal_margin", 2)))
        self.margin = margin
        self.columns = max(12, (128 - margin * 2) // self.char_width)
        self.rows = max(8, (160 - margin * 2) // self.line_height)
        self.screen = pyte.Screen(self.columns, self.rows)
        self.stream = pyte.Stream(self.screen)
        self.lock = threading.RLock()
        self.stop_event = threading.Event()
        self.fd: int | None = None
        self.pid: int | None = None
        self.process: subprocess.Popen[bytes] | None = None
        self.reader: threading.Thread | None = None
        self.exited = False

    def start(self) -> None:
        if self.fd is not None:
            return
        user = _terminal_user(str(self.config.get("terminal_user", "")).strip())
        if os.getuid() != 0 and os.getuid() != user.pw_uid:
            raise RuntimeError("terminal_user must match the unprivileged service user")
        shell = user.pw_shell or "/bin/bash"
        setsid = next(
            (path for path in ("/usr/bin/setsid", "/bin/setsid") if Path(path).is_file()),
            None,
        )
        if setsid is None:
            raise RuntimeError("util-linux setsid is required for terminal mode")
        environment = os.environ.copy()
        environment.update({
            "HOME": user.pw_dir,
            "USER": user.pw_name,
            "LOGNAME": user.pw_name,
            "SHELL": shell,
            "TERM": "xterm-256color",
            "COLUMNS": str(self.columns),
            "LINES": str(self.rows),
        })
        master, slave = pty.openpty()
        identity: dict[str, Any] = {}
        if os.getuid() == 0:
            identity = {
                "user": user.pw_uid,
                "group": user.pw_gid,
                "extra_groups": os.getgrouplist(user.pw_name, user.pw_gid),
            }
        try:
            process = subprocess.Popen(
                [setsid, "--ctty", "--wait", shell, "-l"],
                stdin=slave,
                stdout=slave,
                stderr=slave,
                cwd=user.pw_dir,
                env=environment,
                close_fds=True,
                **identity,
            )
        except Exception:
            os.close(master)
            raise
        finally:
            os.close(slave)
        self.process = process
        self.pid = process.pid
        self.fd = master
        os.set_blocking(master, False)
        fcntl.ioctl(
            master,
            termios.TIOCSWINSZ,
            struct.pack("HHHH", self.rows, self.columns, 0, 0),
        )
        self.stop_event.clear()
        self.exited = False
        self.reader = threading.Thread(
            target=self._reader,
            name="relaylink-pty",
            daemon=True,
        )
        self.reader.start()
        print(
            f"DISPLAY: Terminal mode PTY {self.columns}x{self.rows} as {user.pw_name}",
            flush=True,
        )

    def _reader(self) -> None:
        assert self.fd is not None
        fd = self.fd
        decoder = codecs.getincrementaldecoder("utf-8")("replace")
        while not self.stop_event.is_set():
            try:
                readable, _, _ = select.select([fd], [], [], 0.25)
                if not readable:
                    continue
                data = os.read(fd, 8192)
                if not data:
                    break
                text = decoder.decode(data)
                if text:
                    with self.lock:
                        self.stream.feed(text)
            except (OSError, ValueError):
                break
        self.exited = True
        if not self.stop_event.is_set():
            with self.lock:
                self.stream.feed("\r\n[SHELL EXITED - PRESS SW]\r\n")

    def write(self, data: bytes) -> None:
        if self.fd is None or self.exited or not data:
            return
        try:
            os.write(self.fd, data)
        except OSError:
            self.exited = True

    def _color(self, value: Any, default: str) -> str:
        if not value:
            return default
        text = str(value).lower()
        if text == "default":
            return default
        if text in self.colors:
            return self.colors[text]
        if len(text) == 6:
            try:
                int(text, 16)
                return "#" + text
            except ValueError:
                pass
        return default

    def render(self) -> Image.Image:
        image = Image.new("RGB", (128, 160), self.background)
        draw = ImageDraw.Draw(image)
        with self.lock:
            for row in range(self.rows):
                line = self.screen.buffer[row]
                for column in range(self.columns):
                    char = line[column]
                    data = char.data or " "
                    foreground = self._color(char.fg, self.colors["foreground"])
                    background = self._color(char.bg, self.background)
                    if getattr(char, "reverse", False):
                        foreground, background = background, foreground
                    x = self.margin + column * self.char_width
                    y = self.margin + row * self.line_height
                    if background != self.background:
                        draw.rectangle(
                            (x, y, x + self.char_width - 1, y + self.line_height - 1),
                            fill=background,
                        )
                    draw.text((x, y), data, font=self.font, fill=foreground)
            if not self.exited and not getattr(self.screen.cursor, "hidden", False):
                cursor = self.screen.cursor
                x = self.margin + cursor.x * self.char_width
                y = self.margin + cursor.y * self.line_height
                draw.rectangle(
                    (x, y + self.line_height - 2, x + self.char_width - 1, y + self.line_height - 1),
                    fill=self.colors["cursor"],
                )
        return image

    def close(self) -> None:
        self.stop_event.set()
        fd, pid, process = self.fd, self.pid, self.process
        self.fd = None
        self.pid = None
        self.process = None
        if process is not None and process.poll() is None:
            try:
                os.killpg(process.pid, signal.SIGHUP)
            except ProcessLookupError:
                pass
        if fd is not None:
            try:
                os.close(fd)
            except OSError:
                pass
        if self.reader is not None:
            self.reader.join(timeout=1.0)
            self.reader = None
        if process is not None:
            try:
                process.wait(timeout=1.0)
            except subprocess.TimeoutExpired:
                process.terminate()
                try:
                    process.wait(timeout=0.5)
                except subprocess.TimeoutExpired:
                    process.kill()


class KeyboardInput:
    """Hot-pluggable evdev keyboard reader with a reserved mode hotkey."""

    SHIFT_KEYS = {"KEY_LEFTSHIFT", "KEY_RIGHTSHIFT"}
    CTRL_KEYS = {"KEY_LEFTCTRL", "KEY_RIGHTCTRL"}
    ALT_KEYS = {"KEY_LEFTALT", "KEY_RIGHTALT"}
    SPECIAL = {
        "KEY_ENTER": b"\r",
        "KEY_KPENTER": b"\r",
        "KEY_TAB": b"\t",
        "KEY_BACKSPACE": b"\x7f",
        "KEY_ESC": b"\x1b",
        "KEY_UP": b"\x1b[A",
        "KEY_DOWN": b"\x1b[B",
        "KEY_RIGHT": b"\x1b[C",
        "KEY_LEFT": b"\x1b[D",
        "KEY_HOME": b"\x1b[H",
        "KEY_END": b"\x1b[F",
        "KEY_DELETE": b"\x1b[3~",
        "KEY_PAGEUP": b"\x1b[5~",
        "KEY_PAGEDOWN": b"\x1b[6~",
        "KEY_INSERT": b"\x1b[2~",
    }
    PLAIN = {
        "KEY_SPACE": (" ", " "),
        "KEY_1": ("1", "!"), "KEY_2": ("2", "@"),
        "KEY_3": ("3", "#"), "KEY_4": ("4", "$"),
        "KEY_5": ("5", "%"), "KEY_6": ("6", "^"),
        "KEY_7": ("7", "&"), "KEY_8": ("8", "*"),
        "KEY_9": ("9", "("), "KEY_0": ("0", ")"),
        "KEY_MINUS": ("-", "_"), "KEY_EQUAL": ("=", "+"),
        "KEY_LEFTBRACE": ("[", "{"), "KEY_RIGHTBRACE": ("]", "}"),
        "KEY_BACKSLASH": ("\\", "|"), "KEY_SEMICOLON": (";", ":"),
        "KEY_APOSTROPHE": ("'", '"'), "KEY_GRAVE": ("`", "~"),
        "KEY_COMMA": (",", "<"), "KEY_DOT": (".", ">"),
        "KEY_SLASH": ("/", "?"),
        "KEY_KP0": ("0", "0"), "KEY_KP1": ("1", "1"),
        "KEY_KP2": ("2", "2"), "KEY_KP3": ("3", "3"),
        "KEY_KP4": ("4", "4"), "KEY_KP5": ("5", "5"),
        "KEY_KP6": ("6", "6"), "KEY_KP7": ("7", "7"),
        "KEY_KP8": ("8", "8"), "KEY_KP9": ("9", "9"),
        "KEY_KPMINUS": ("-", "-"), "KEY_KPPLUS": ("+", "+"),
    }

    def __init__(
        self,
        on_terminal_mode: Callable[[], None],
        terminal_active: Callable[[], bool],
        terminal_write: Callable[[bytes], None],
        relaylink_write: Callable[[bytes], None] | None = None,
    ) -> None:
        self.on_terminal_mode = on_terminal_mode
        self.terminal_active = terminal_active
        self.terminal_write = terminal_write
        self.relaylink_write = relaylink_write
        self.stop_event = threading.Event()
        self.thread: threading.Thread | None = None
        self.devices: dict[str, Any] = {}
        self.pressed: set[str] = set()
        self.caps_lock = False

    @property
    def available(self) -> bool:
        return InputDevice is not None and ecodes is not None

    def start(self) -> None:
        if not self.available:
            print("INPUT: python3-evdev unavailable; keyboard disabled", flush=True)
            return
        self.thread = threading.Thread(
            target=self._worker,
            name="relaylink-keyboard",
            daemon=True,
        )
        self.thread.start()

    @staticmethod
    def _key_name(code: int) -> str:
        value = ecodes.KEY.get(code, "")
        return value[0] if isinstance(value, list) else str(value)

    @staticmethod
    def _is_keyboard(device: Any) -> bool:
        try:
            keys = set(device.capabilities().get(ecodes.EV_KEY, []))
            return ecodes.KEY_A in keys and ecodes.KEY_ENTER in keys
        except OSError:
            return False

    def _rescan(self) -> None:
        paths = {str(path) for path in Path("/dev/input").glob("event*")}
        for path in set(self.devices) - paths:
            self.devices.pop(path).close()
            self.pressed.clear()
            print(f"INPUT: Keyboard detached ({path})", flush=True)
        for path in paths - set(self.devices):
            try:
                device = InputDevice(path)
                if not self._is_keyboard(device):
                    device.close()
                    continue
                self.devices[path] = device
                print(f"INPUT: Keyboard attached ({device.name}, {path})", flush=True)
            except (OSError, PermissionError):
                continue

    def _translate(self, name: str) -> bytes:
        shift = bool(self.pressed & self.SHIFT_KEYS)
        control = bool(self.pressed & self.CTRL_KEYS)
        alt = bool(self.pressed & self.ALT_KEYS)
        if name in self.SPECIAL:
            result = self.SPECIAL[name]
        elif name.startswith("KEY_") and len(name) == 5 and name[-1].isalpha():
            letter = name[-1].lower()
            if control:
                result = bytes((ord(letter) - 96,))
            else:
                upper = shift ^ self.caps_lock
                result = (letter.upper() if upper else letter).encode()
        elif name in self.PLAIN:
            result = self.PLAIN[name][1 if shift else 0].encode()
        elif name.startswith("KEY_F") and name[5:].isdigit():
            number = int(name[5:])
            function_keys = {
                1: b"\x1bOP", 2: b"\x1bOQ", 3: b"\x1bOR", 4: b"\x1bOS",
                5: b"\x1b[15~", 6: b"\x1b[17~", 7: b"\x1b[18~",
                8: b"\x1b[19~", 9: b"\x1b[20~", 10: b"\x1b[21~",
                11: b"\x1b[23~", 12: b"\x1b[24~",
            }
            result = function_keys.get(number, b"")
        else:
            result = b""
        return b"\x1b" + result if alt and result else result

    def _event(self, event: Any) -> None:
        if event.type != ecodes.EV_KEY:
            return
        name = self._key_name(event.code)
        if not name:
            return
        if event.value == 0:
            self.pressed.discard(name)
            return
        self.pressed.add(name)
        if name == "KEY_CAPSLOCK" and event.value == 1:
            self.caps_lock = not self.caps_lock
            return
        hotkey = (
            name == "KEY_L"
            and bool(self.pressed & self.CTRL_KEYS)
            and bool(self.pressed & self.SHIFT_KEYS)
        )
        if hotkey:
            print("INPUT: CTRL+SHIFT+L -> terminal mode", flush=True)
            self.on_terminal_mode()
            return
        if self.terminal_active():
            translated = self._translate(name)
            if translated:
                self.terminal_write(translated)
        elif self.relaylink_write is not None:
            translated = self._translate(name)
            if translated:
                self.relaylink_write(translated)

    def _worker(self) -> None:
        last_scan = 0.0
        while not self.stop_event.is_set():
            now = time.monotonic()
            if now - last_scan >= 2.0:
                self._rescan()
                last_scan = now
            devices = list(self.devices.values())
            if not devices:
                self.stop_event.wait(0.25)
                continue
            try:
                readable, _, _ = select.select(devices, [], [], 0.5)
                for device in readable:
                    for event in device.read():
                        self._event(event)
            except (OSError, ValueError):
                for device in self.devices.values():
                    device.close()
                self.devices.clear()

    def close(self) -> None:
        self.stop_event.set()
        if self.thread is not None:
            self.thread.join(timeout=2.0)
        for device in self.devices.values():
            device.close()
        self.devices.clear()
