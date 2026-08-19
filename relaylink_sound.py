#!/usr/bin/env python3
"""Non-blocking acoustic identity and piezo control for RelayLink Mark II."""
from __future__ import annotations

import threading
import time
from collections import deque
from dataclasses import dataclass
from typing import Any

try:
    from gpiozero import TonalBuzzer
except Exception:
    TonalBuzzer = None


@dataclass(frozen=True)
class ToneStep:
    """One tone or pause in a RelayLink sound sequence."""

    frequency_hz: int | None
    duration_seconds: float


def _tone(frequency_hz: int, duration_ms: int) -> ToneStep:
    return ToneStep(frequency_hz, duration_ms / 1000.0)


def _pause(duration_ms: int) -> ToneStep:
    return ToneStep(None, duration_ms / 1000.0)


# Keep every acoustic signature here so the sound language can be tuned safely.
SOUND_SEQUENCES: dict[str, tuple[ToneStep, ...]] = {
    "startup": (
        _tone(330, 70),
        _pause(45),
        _tone(990, 45),
        _pause(90),
        _tone(660, 110),
        _pause(35),
        _tone(1320, 55),
    ),
    "warning": (
        _tone(740, 180),
        _tone(520, 180),
        _tone(740, 180),
        _tone(520, 180),
        _pause(600),
    ),
    "usb_in": (
        _tone(1200, 35),
        _pause(30),
        _tone(1200, 35),
        _pause(30),
        _tone(800, 55),
    ),
    "usb_out": (
        _tone(800, 55),
        _pause(30),
        _tone(1200, 35),
        _pause(30),
        _tone(1200, 35),
    ),
    "reboot": (
        _tone(900, 60),
        _tone(450, 130),
        _pause(180),
        _tone(450, 40),
        _tone(900, 40),
    ),
}


class SoundController:
    """Serialize piezo events on one worker without blocking the panel loop."""

    def __init__(
        self,
        output: Any | None = None,
        *,
        duration_scale: float = 1.0,
        enabled: bool = True,
    ) -> None:
        self.output = output
        self._enabled = bool(enabled)
        self.duration_scale = max(0.0, float(duration_scale))
        self.condition = threading.Condition(threading.RLock())
        self.output_lock = threading.Lock()
        self.queue: deque[tuple[str, tuple[ToneStep, ...]]] = deque(maxlen=16)
        self.warning_requested = False
        self.closed = False
        self.failed = False
        self.generation = 0
        self.playing_name: str | None = None
        self.worker: threading.Thread | None = None
        if output is not None:
            self.worker = threading.Thread(
                target=self._worker,
                name="relaylink-sound",
                daemon=True,
            )
            self.worker.start()

    @property
    def available(self) -> bool:
        with self.condition:
            return self.output is not None and not self.failed and not self.closed

    @property
    def enabled(self) -> bool:
        with self.condition:
            return self._enabled

    def set_enabled(self, enabled: bool) -> None:
        with self.condition:
            self._enabled = bool(enabled)
            if not self._enabled:
                self.generation += 1
                self.queue.clear()
                self.warning_requested = False
            self.condition.notify_all()
        if not enabled:
            self._silence()

    @property
    def warning_active(self) -> bool:
        with self.condition:
            return self.warning_requested

    @classmethod
    def for_gpio(cls, pin: int, *, enabled: bool = True) -> "SoundController":
        if TonalBuzzer is None:
            raise RuntimeError("gpiozero TonalBuzzer is unavailable")
        # Three octaves around A4 cover every RelayLink tone, including 1320 Hz.
        return cls(TonalBuzzer(int(pin), octaves=3), enabled=enabled)

    def _enqueue(self, name: str, *, replace: bool = False) -> bool:
        with self.condition:
            if not self.available or not self._enabled:
                return False
            if replace:
                self.generation += 1
                self.queue.clear()
                self.warning_requested = False
            item = (name, SOUND_SEQUENCES[name])
            if replace:
                self.queue.appendleft(item)
            else:
                self.queue.append(item)
            self.condition.notify_all()
            return True

    def sound_startup(self) -> bool:
        return self._enqueue("startup")

    def sound_warning_start(self) -> bool:
        with self.condition:
            if not self.available or not self._enabled:
                return False
            self.warning_requested = True
            self.condition.notify_all()
            return True

    def sound_warning_stop(self) -> None:
        with self.condition:
            warning_is_playing = self.playing_name == "warning"
            self.warning_requested = False
            self.condition.notify_all()
        if warning_is_playing:
            self._silence()

    def sound_usb_in(self) -> bool:
        return self._enqueue("usb_in")

    def sound_usb_out(self) -> bool:
        return self._enqueue("usb_out")

    def sound_reboot(self) -> bool:
        return self._enqueue("reboot", replace=True)

    def _drive(self, frequency_hz: int | None) -> bool:
        try:
            with self.condition:
                output = self.output
                if output is None or self.closed or self.failed or not self._enabled:
                    return False
                with self.output_lock:
                    if frequency_hz is None:
                        output.stop()
                    else:
                        output.play(float(frequency_hz))
            return True
        except Exception as exc:
            print(f"SOUND: Piezo output failed: {exc}", flush=True)
            with self.condition:
                self.failed = True
                self.warning_requested = False
                self.queue.clear()
                self.condition.notify_all()
            return False

    def _silence(self) -> None:
        output = self.output
        if output is None:
            return
        try:
            with self.output_lock:
                output.stop()
        except Exception:
            pass

    def _wait_step(self, duration: float, generation: int, repeating: bool) -> bool:
        deadline = time.monotonic() + duration * self.duration_scale
        with self.condition:
            while True:
                if self.closed or self.failed or not self._enabled or generation != self.generation:
                    return False
                if repeating and (not self.warning_requested or self.queue):
                    return False
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    return True
                self.condition.wait(remaining)

    def _play_sequence(
        self,
        sequence: tuple[ToneStep, ...],
        generation: int,
        *,
        repeating: bool,
    ) -> None:
        for step in sequence:
            with self.condition:
                cancelled = (
                    self.closed
                    or self.failed
                    or not self._enabled
                    or generation != self.generation
                    or (repeating and (not self.warning_requested or self.queue))
                )
            if cancelled or not self._drive(step.frequency_hz):
                break
            if not self._wait_step(step.duration_seconds, generation, repeating):
                break
        self._silence()

    def _worker(self) -> None:
        while True:
            with self.condition:
                while (
                    not self.closed
                    and not self.failed
                    and not self.queue
                    and not self.warning_requested
                ):
                    self.condition.wait()
                if self.closed or self.failed:
                    break
                if self.queue:
                    name, sequence = self.queue.popleft()
                    repeating = False
                else:
                    name, sequence = "warning", SOUND_SEQUENCES["warning"]
                    repeating = True
                generation = self.generation
                self.playing_name = name
            self._play_sequence(sequence, generation, repeating=repeating)
            with self.condition:
                self.playing_name = None
                self.condition.notify_all()
        self._silence()

    def wait_idle(self, timeout: float = 1.0) -> bool:
        deadline = time.monotonic() + max(0.0, timeout)
        with self.condition:
            while self.playing_name is not None or self.queue or self.warning_requested:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    return False
                self.condition.wait(remaining)
            return True

    def close(self) -> None:
        with self.condition:
            if self.closed:
                return
            self.closed = True
            self.warning_requested = False
            self.queue.clear()
            self.generation += 1
            self.condition.notify_all()
        self._silence()
        if self.worker is not None:
            self.worker.join(timeout=1.0)
            self.worker = None
        output = self.output
        self.output = None
        if output is not None:
            try:
                output.close()
            except Exception:
                pass
