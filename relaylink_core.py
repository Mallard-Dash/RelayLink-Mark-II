#!/usr/bin/env python3
"""Hardware-independent state logic for RelayLink Mark-II V2."""
from __future__ import annotations

import json
import sqlite3
import threading
import time
from dataclasses import dataclass, field
from enum import Enum
from pathlib import Path
from typing import Any, Callable, Iterable


LED_ROLES = ("power", "io", "link", "fan", "warn", "temp")


class LedPattern(str, Enum):
    OFF = "off"
    SOLID = "solid"
    SLOW_BLINK = "slow_blink"
    BLINK = "blink"
    FAST_BLINK = "fast_blink"
    DOUBLE_BLINK = "double_blink"


def pattern_is_on(
    pattern: LedPattern,
    now: float,
    rates: dict[str, float] | None = None,
) -> bool:
    """Return the output level for a pattern without sleeping."""
    rates = rates or {}
    if pattern == LedPattern.OFF:
        return False
    if pattern == LedPattern.SOLID:
        return True
    if pattern == LedPattern.DOUBLE_BLINK:
        period = max(0.4, float(rates.get("double_period", 1.4)))
        phase = now % period
        pulse = max(0.04, float(rates.get("double_pulse", 0.12)))
        gap = max(0.04, float(rates.get("double_gap", 0.12)))
        return phase < pulse or pulse + gap <= phase < pulse * 2 + gap

    periods = {
        LedPattern.SLOW_BLINK: max(0.2, float(rates.get("slow_period", 2.0))),
        LedPattern.BLINK: max(0.12, float(rates.get("blink_period", 0.8))),
        LedPattern.FAST_BLINK: max(0.08, float(rates.get("fast_period", 0.3))),
    }
    period = periods[pattern]
    return now % period < period / 2.0


@dataclass(frozen=True)
class WarningCondition:
    key: str
    title: str
    detail: str = ""
    severity: str = "warning"
    priority: int = 80
    source: str = "system"
    led_patterns: dict[str, LedPattern] = field(default_factory=dict)

    @property
    def message(self) -> str:
        return f"{self.title} {self.detail}".strip()


class WarningStore:
    """Persistent active warning list with acknowledgement re-notification."""

    def __init__(self, path: Path, repeat_seconds: float = 300.0) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(path, check_same_thread=False)
        self.lock = threading.RLock()
        self.repeat_seconds = max(1.0, float(repeat_seconds))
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
        self._migrate()

    def _migrate(self) -> None:
        columns = {
            row[1]
            for row in self.db.execute("PRAGMA table_info(warnings)")
        }
        additions = {
            "title": "TEXT NOT NULL DEFAULT ''",
            "detail": "TEXT NOT NULL DEFAULT ''",
            "priority": "INTEGER NOT NULL DEFAULT 80",
            "source": "TEXT NOT NULL DEFAULT 'system'",
            "led_patterns": "TEXT NOT NULL DEFAULT '{}'",
            "acknowledged_at": "REAL",
        }
        for name, declaration in additions.items():
            if name not in columns:
                self.db.execute(
                    f"ALTER TABLE warnings ADD COLUMN {name} {declaration}"
                )
        self.db.commit()

    def sync(self, conditions: Iterable[WarningCondition]) -> None:
        now = time.time()
        current = {condition.key: condition for condition in conditions}
        with self.lock:
            known = {
                row[0]: (bool(row[1]), row[2])
                for row in self.db.execute(
                    "SELECT warning_key, acknowledged, acknowledged_at "
                    "FROM warnings WHERE active=1"
                )
            }
            for key, condition in current.items():
                encoded_patterns = json.dumps(
                    {
                        role: pattern.value
                        for role, pattern in condition.led_patterns.items()
                    },
                    separators=(",", ":"),
                )
                if key in known:
                    acknowledged, acknowledged_at = known[key]
                    rearm = (
                        acknowledged
                        and acknowledged_at is not None
                        and now - float(acknowledged_at) >= self.repeat_seconds
                    )
                    self.db.execute(
                        """
                        UPDATE warnings SET message=?, title=?, detail=?,
                            severity=?, priority=?, source=?, led_patterns=?,
                            last_seen=?, acknowledged=CASE WHEN ? THEN 0 ELSE acknowledged END,
                            acknowledged_at=CASE WHEN ? THEN NULL ELSE acknowledged_at END
                        WHERE warning_key=?
                        """,
                        (
                            condition.message,
                            condition.title,
                            condition.detail,
                            condition.severity,
                            condition.priority,
                            condition.source,
                            encoded_patterns,
                            now,
                            int(rearm),
                            int(rearm),
                            key,
                        ),
                    )
                else:
                    self.db.execute(
                        """
                        INSERT INTO warnings (
                            warning_key, message, title, detail, severity,
                            priority, source, led_patterns, active,
                            acknowledged, acknowledged_at, first_seen, last_seen
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, 1, 0, NULL, ?, ?)
                        ON CONFLICT(warning_key) DO UPDATE SET
                            message=excluded.message, title=excluded.title,
                            detail=excluded.detail, severity=excluded.severity,
                            priority=excluded.priority, source=excluded.source,
                            led_patterns=excluded.led_patterns, active=1,
                            acknowledged=0, acknowledged_at=NULL,
                            first_seen=excluded.first_seen,
                            last_seen=excluded.last_seen
                        """,
                        (
                            key,
                            condition.message,
                            condition.title,
                            condition.detail,
                            condition.severity,
                            condition.priority,
                            condition.source,
                            encoded_patterns,
                            now,
                            now,
                        ),
                    )

            for key in set(known) - set(current):
                self.db.execute(
                    "UPDATE warnings SET active=0 WHERE warning_key=?", (key,)
                )
            self.db.commit()

    def acknowledge_all(self) -> None:
        """Acknowledge live faults and remove ended history in one action."""
        now = time.time()
        with self.lock:
            self.db.execute("DELETE FROM warnings WHERE active=0")
            self.db.execute(
                "UPDATE warnings SET acknowledged=1, acknowledged_at=? "
                "WHERE active=1",
                (now,),
            )
            self.db.commit()

    def active(self, include_acknowledged: bool = True) -> list[dict[str, Any]]:
        sql = """
            SELECT warning_key, message, title, detail, severity, priority,
                   source, led_patterns, acknowledged, first_seen, last_seen
            FROM warnings WHERE active=1
        """
        if not include_acknowledged:
            sql += " AND acknowledged=0"
        sql += " ORDER BY priority, first_seen"
        with self.lock:
            rows = list(self.db.execute(sql))
        result: list[dict[str, Any]] = []
        for row in rows:
            try:
                patterns = json.loads(row[7])
            except (TypeError, json.JSONDecodeError):
                patterns = {}
            result.append(
                {
                    "key": row[0],
                    "message": row[1],
                    "title": row[2] or row[1],
                    "detail": row[3],
                    "severity": row[4],
                    "priority": int(row[5]),
                    "source": row[6],
                    "led_patterns": patterns,
                    "acknowledged": bool(row[8]),
                    "first_seen": row[9],
                    "last_seen": row[10],
                }
            )
        return result


    def close(self) -> None:
        with self.lock:
            self.db.close()

@dataclass
class _TestStep:
    patterns: dict[str, LedPattern]
    duration: float


class LEDController:
    """The only component allowed to write LED GPIO output levels."""

    def __init__(
        self,
        outputs: dict[str, Any],
        rates: dict[str, float] | None = None,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.outputs = outputs
        self.rates = rates or {}
        self.clock = clock
        self.lock = threading.RLock()
        self.normal = {role: LedPattern.OFF for role in LED_ROLES}
        self.steps: list[_TestStep] = []
        self.step_started = self.clock()
        self.test_label = ""
        self.last_levels: dict[str, bool] = {}

    @property
    def test_active(self) -> bool:
        with self.lock:
            return bool(self.steps)

    def set_normal(self, patterns: dict[str, LedPattern]) -> None:
        with self.lock:
            self.normal = {
                role: patterns.get(role, LedPattern.OFF) for role in LED_ROLES
            }

    def start_startup(self, lamp_test_seconds: float, init_seconds: float) -> None:
        all_on = {role: LedPattern.SOLID for role in LED_ROLES}
        pwr_blink = {role: LedPattern.OFF for role in LED_ROLES}
        pwr_blink["power"] = LedPattern.BLINK
        self._start_steps(
            "startup lamp test",
            [
                _TestStep(all_on, max(0.1, lamp_test_seconds)),
                _TestStep(pwr_blink, max(0.0, init_seconds)),
            ],
        )

    def start_test(self, role: str) -> bool:
        role = role.lower()
        if role != "all" and role not in LED_ROLES:
            raise ValueError(f"Unknown LED role: {role}")
        with self.lock:
            if self.steps:
                return False
        off = {item: LedPattern.OFF for item in LED_ROLES}
        steps: list[_TestStep] = []
        if role == "all":
            for item in LED_ROLES:
                state = dict(off)
                state[item] = LedPattern.SOLID
                steps.append(_TestStep(state, 0.45))
            steps.append(
                _TestStep({item: LedPattern.SOLID for item in LED_ROLES}, 1.0)
            )
        else:
            for pattern, duration in (
                (LedPattern.SOLID, 1.0),
                (LedPattern.SLOW_BLINK, 2.0),
                (LedPattern.FAST_BLINK, 1.2),
                (LedPattern.OFF, 0.3),
            ):
                state = dict(off)
                state[role] = pattern
                steps.append(_TestStep(state, duration))
        self._start_steps(f"{role.upper()} LED", steps)
        return True

    def _start_steps(self, label: str, steps: list[_TestStep]) -> None:
        with self.lock:
            self.test_label = label
            self.steps = steps
            self.step_started = self.clock()

    def cancel_test(self) -> None:
        with self.lock:
            self.steps = []
            self.test_label = ""

    def current_patterns(self, now: float | None = None) -> dict[str, LedPattern]:
        now = self.clock() if now is None else now
        with self.lock:
            while self.steps and now - self.step_started >= self.steps[0].duration:
                self.step_started += self.steps[0].duration
                self.steps.pop(0)
            if not self.steps:
                self.test_label = ""
                return dict(self.normal)
            return dict(self.steps[0].patterns)

    def update(self, now: float | None = None) -> dict[str, bool]:
        now = self.clock() if now is None else now
        patterns = self.current_patterns(now)
        levels = {
            role: pattern_is_on(patterns[role], now, self.rates)
            for role in LED_ROLES
        }
        with self.lock:
            for role, level in levels.items():
                if self.last_levels.get(role) == level:
                    continue
                output = self.outputs.get(role)
                if output is not None:
                    output.on() if level else output.off()
                self.last_levels[role] = level
        return levels

    def all_off(self) -> None:
        self.cancel_test()
        self.set_normal({})
        self.update()


def warning_led_patterns(
    active_warnings: list[dict[str, Any]],
    *,
    internet_online: bool,
    io_active: bool,
    fan_monitored: bool,
    fan_ok: bool | None,
) -> dict[str, LedPattern]:
    """Resolve one deterministic alarm pattern over normal live status."""
    patterns = {
        "power": LedPattern.SOLID,
        "io": LedPattern.BLINK if io_active else LedPattern.OFF,
        "link": LedPattern.SOLID if internet_online else LedPattern.OFF,
        "fan": (
            LedPattern.SOLID
            if fan_monitored and fan_ok is True
            else LedPattern.BLINK
            if fan_monitored and fan_ok is False
            else LedPattern.OFF
        ),
        "warn": LedPattern.OFF,
        "temp": LedPattern.OFF,
    }
    if not active_warnings:
        return patterns
    selected = min(
        active_warnings,
        key=lambda item: (int(item.get("priority", 999)), item.get("key", "")),
    )
    for role, raw_pattern in selected.get("led_patterns", {}).items():
        if role not in patterns:
            continue
        try:
            patterns[role] = LedPattern(raw_pattern)
        except ValueError:
            continue
    return patterns
