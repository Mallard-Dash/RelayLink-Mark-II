#!/usr/bin/env python3
"""Single-owner logical display pipeline for TFT and optional HDMI mirror."""
from __future__ import annotations

import fcntl
import os
import sys
import threading
import time
from array import array
from pathlib import Path
from typing import Any

from PIL import Image


LOGICAL_SIZE = (128, 160)


def _framebuffer_info(path: str) -> tuple[int, int, int, int]:
    name = Path(path).name
    base = Path("/sys/class/graphics") / name
    width, height = LOGICAL_SIZE
    bits = 16
    try:
        width, height = (
            int(value)
            for value in (base / "virtual_size").read_text().strip().split(",", 1)
        )
    except (OSError, ValueError):
        pass
    try:
        bits = int((base / "bits_per_pixel").read_text().strip())
    except (OSError, ValueError):
        pass
    row_bytes = width * max(1, bits // 8)
    try:
        stride = int((base / "stride").read_text().strip())
    except (OSError, ValueError):
        stride = row_bytes
    if stride < row_bytes:
        raise RuntimeError(f"{path} stride {stride} is smaller than {row_bytes}")
    return width, height, bits, stride


class FramebufferSink:
    """A framebuffer sink; application frames are its only write source."""

    def __init__(
        self,
        path: str,
        rotation: int = 0,
        *,
        role: str = "tft",
    ) -> None:
        if rotation not in (0, 180):
            raise ValueError("rotation must be 0 or 180")
        self.path = path
        self.rotation = rotation
        self.role = role
        self.width, self.height, self.bits_per_pixel, self.stride = (
            _framebuffer_info(path)
        )
        self.row_bytes = self.width * max(1, self.bits_per_pixel // 8)
        if role == "tft" and (self.width, self.height) != LOGICAL_SIZE:
            raise RuntimeError(
                f"TFT {path} reports {self.width}x{self.height}; expected 128x160. "
                "Set framebuffer to the actual TFT fb device."
            )
        if self.bits_per_pixel not in (16, 24, 32):
            raise RuntimeError(
                f"Unsupported {path} framebuffer depth: {self.bits_per_pixel}"
            )
        self.handle = open(path, "r+b", buffering=0)

    def _compose(self, image: Image.Image) -> Image.Image:
        if image.size != LOGICAL_SIZE:
            raise ValueError(f"Logical frame must be 128x160, got {image.size}")
        if self.role == "tft":
            return (
                image.transpose(Image.Transpose.ROTATE_180)
                if self.rotation == 180
                else image
            ).convert("RGB")

        target = Image.new("RGB", (self.width, self.height), "black")
        factor = min(self.width // image.width, self.height // image.height)
        if factor >= 1:
            size = (image.width * factor, image.height * factor)
        else:
            ratio = min(self.width / image.width, self.height / image.height)
            size = (
                max(1, round(image.width * ratio)),
                max(1, round(image.height * ratio)),
            )
        scaled = image.convert("RGB").resize(size, Image.Resampling.NEAREST)
        target.paste(
            scaled,
            ((self.width - size[0]) // 2, (self.height - size[1]) // 2),
        )
        return target

    def _encode(self, image: Image.Image) -> bytes | bytearray:
        if self.bits_per_pixel == 32:
            packed = image.tobytes("raw", "BGRX")
        elif self.bits_per_pixel == 24:
            packed = image.tobytes("raw", "BGR")
        else:
            pixel_data = (
                image.get_flattened_data()
                if hasattr(image, "get_flattened_data")
                else image.getdata()
            )
            pixels = array(
                "H",
                (
                    ((red & 0xF8) << 8)
                    | ((green & 0xFC) << 3)
                    | (blue >> 3)
                    for red, green, blue in pixel_data
                ),
            )
            if sys.byteorder != "little":
                pixels.byteswap()
            packed = pixels.tobytes()
        if self.stride == self.row_bytes:
            return packed
        padded = bytearray(self.stride * self.height)
        for row in range(self.height):
            source = row * self.row_bytes
            target = row * self.stride
            padded[target : target + self.row_bytes] = packed[
                source : source + self.row_bytes
            ]
        return padded

    def show(self, image: Image.Image) -> None:
        data = self._encode(self._compose(image))
        self.handle.seek(0)
        written = 0
        while written < len(data):
            count = self.handle.write(data[written:])
            if not count:
                raise OSError(f"Short framebuffer write to {self.path} at {written}")
            written += count

    def close(self) -> None:
        self.handle.close()


class HDMIMirror:
    """Best-effort hot-pluggable fbdev mirror fed by the logical frame."""

    def __init__(self, tft_path: str, config: dict[str, Any]) -> None:
        self.tft_path = str(Path(tft_path).resolve())
        self.config = config
        self.sinks: dict[str, FramebufferSink] = {}
        self.last_scan = 0.0
        self.was_connected = False

    @staticmethod
    def _connector_connected() -> bool | None:
        statuses = list(Path("/sys/class/drm").glob("card*-HDMI-*/status"))
        if not statuses:
            return None
        for status in statuses:
            try:
                if status.read_text().strip() == "connected":
                    return True
            except OSError:
                continue
        return False

    @staticmethod
    def _looks_like_drm_framebuffer(path: Path) -> bool:
        name_path = Path("/sys/class/graphics") / path.name / "name"
        try:
            name = name_path.read_text().strip().lower()
        except OSError:
            return False
        return any(token in name for token in ("drm", "vc4", "hdmi"))

    def _candidates(self) -> list[str]:
        configured = self.config.get("hdmi_framebuffers", "auto")
        if isinstance(configured, list):
            candidates = [Path(str(item)) for item in configured]
        elif configured in (None, False, "off"):
            candidates = []
        else:
            candidates = [
                path
                for path in sorted(Path("/dev").glob("fb*"))
                if self._looks_like_drm_framebuffer(path)
            ]
        return [
            str(path)
            for path in candidates
            if path.exists() and str(path.resolve()) != self.tft_path
        ]

    def _scan(self, now: float) -> None:
        interval = max(0.5, float(self.config.get("hdmi_scan_seconds", 2.0)))
        if now - self.last_scan < interval:
            return
        self.last_scan = now
        connector = self._connector_connected()
        candidates = set(self._candidates()) if connector is not False else set()
        for path in set(self.sinks) - candidates:
            self.sinks.pop(path).close()
        for path in candidates - set(self.sinks):
            try:
                self.sinks[path] = FramebufferSink(path, role="hdmi")
            except Exception as exc:
                print(f"DISPLAY: HDMI backend {path} unavailable: {exc}", flush=True)
        connected = bool(self.sinks)
        if connected != self.was_connected:
            print(
                "DISPLAY: HDMI connected" if connected else "DISPLAY: HDMI disconnected",
                flush=True,
            )
            self.was_connected = connected

    def show(self, image: Image.Image) -> None:
        now = time.monotonic()
        self._scan(now)
        for path, sink in list(self.sinks.items()):
            try:
                sink.show(image)
            except (OSError, ValueError) as exc:
                print(f"DISPLAY: HDMI disconnected ({path}): {exc}", flush=True)
                sink.close()
                self.sinks.pop(path, None)
                self.was_connected = False

    def close(self) -> None:
        for sink in self.sinks.values():
            sink.close()
        self.sinks.clear()


class DisplayController:
    """One logical 128x160 frame, one TFT owner, zero divergent UIs."""

    def __init__(self, config: dict[str, Any]) -> None:
        self.lock = threading.RLock()
        lock_path = Path(str(config.get("display_lock", "/run/relaylink/display.lock")))
        lock_path.parent.mkdir(parents=True, exist_ok=True)
        self.lock_handle = lock_path.open("w")
        try:
            fcntl.flock(self.lock_handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            raise RuntimeError("another process owns the RelayLink display") from exc
        tft_path = str(config.get("framebuffer", "/dev/fb0"))
        self.tft = FramebufferSink(
            tft_path,
            int(config.get("display_rotation", 180)),
            role="tft",
        )
        self.hdmi = HDMIMirror(tft_path, config)
        self.current_frame = Image.new("RGB", LOGICAL_SIZE, "black")
        print(f"DISPLAY: TFT initialized ({tft_path}, exclusive app owner)", flush=True)

    def show(self, image: Image.Image) -> None:
        if image.size != LOGICAL_SIZE:
            raise ValueError(f"Logical frame must be 128x160, got {image.size}")
        with self.lock:
            self.current_frame = image.copy()
            self.tft.show(self.current_frame)
            self.hdmi.show(self.current_frame)

    def clear(self) -> None:
        self.show(Image.new("RGB", LOGICAL_SIZE, "black"))

    def close(self) -> None:
        with self.lock:
            self.hdmi.close()
            self.tft.close()
            fcntl.flock(self.lock_handle, fcntl.LOCK_UN)
            self.lock_handle.close()
