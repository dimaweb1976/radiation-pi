"""Local, opt-in thermostat for two physical DS18B20 readings.

The socket's own countdown (DPS 9) is refreshed while heating. If this
process or the Pi stops, the socket turns itself off after at most 120 seconds.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import threading
from datetime import datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation
from pathlib import Path

LOW = Decimal("16")
HIGH = Decimal("18")
MAX_READING_AGE = timedelta(seconds=90)
LOG_DAYS = 14


def sensor_snapshot(rows: list[dict], ids: tuple[int, ...], now: datetime) -> dict:
    """Keep the last input for each detector, including invalid/old readings."""
    snapshot = {}
    for detector_id in ids:
        candidates = []
        for row in rows:
            if row.get("detectorId") != detector_id:
                continue
            try:
                measured = datetime.fromisoformat(row["measuredAt"].replace("Z", "+00:00"))
                if measured.tzinfo is None:
                    continue
            except (KeyError, AttributeError, ValueError, TypeError):
                continue
            candidates.append((measured, row))
        if not candidates:
            snapshot[str(detector_id)] = None
            continue
        measured, row = max(candidates, key=lambda item: item[0])
        snapshot[str(detector_id)] = {
            "value_c": row.get("value"), "source": row.get("source"),
            "unit": row.get("unit"), "measured_at": measured.isoformat(),
            "age_seconds": round((now - measured).total_seconds(), 1),
        }
    return snapshot


def physical_mean(rows: list[dict], ids: tuple[int, ...], *, now: datetime) -> Decimal:
    """Use each configured detector's latest record; never substitute emulation."""
    if len(ids) != 2 or ids[0] == ids[1]:
        raise ValueError("нужны два разных датчика DS18B20")
    latest = {}
    for row in rows:
        detector_id = row.get("detectorId")
        if detector_id not in ids:
            continue
        try:
            measured = datetime.fromisoformat(row["measuredAt"].replace("Z", "+00:00"))
            if measured.tzinfo is None or measured > now + timedelta(seconds=5):
                continue
        except (KeyError, AttributeError, ValueError, TypeError):
            continue
        if detector_id not in latest or measured > latest[detector_id][0]:
            latest[detector_id] = (measured, row)
    if len(latest) != 2:
        raise ValueError("нет свежих показаний обоих датчиков")
    values = []
    for detector_id in ids:
        measured, row = latest[detector_id]
        if (now - measured > MAX_READING_AGE or row.get("source") != "SENSOR"
                or row.get("unit") != "°C"):
            raise ValueError("показание устарело или получено от эмулятора")
        try:
            value = Decimal(str(row["value"]))
        except (KeyError, InvalidOperation, ValueError, TypeError):
            raise ValueError("некорректная температура") from None
        if not value.is_finite() or not Decimal("-40") <= value <= Decimal("85"):
            raise ValueError("температура вне диапазона DS18B20")
        values.append(value)
    return (sum(values) / 2).quantize(Decimal("0.01"))


def validate_thresholds(low: str | Decimal, high: str | Decimal) -> tuple[Decimal, Decimal]:
    """Accept room-temperature setpoints in tenths, with at least 1 °C hysteresis."""
    try:
        on = Decimal(str(low).replace(",", "."))
        off = Decimal(str(high).replace(",", "."))
    except (InvalidOperation, ValueError):
        raise ValueError("неверный формат порогов") from None
    if (not on.is_finite() or not off.is_finite()
            or not Decimal("5") <= on <= Decimal("30")
            or not Decimal("5") <= off <= Decimal("30")
            or off - on < Decimal("1")
            or on * 10 != (on * 10).to_integral_value()
            or off * 10 != (off * 10).to_integral_value()):
        raise ValueError("пороги: 5–30 °C, шаг 0,1 °C, разница не меньше 1 °C")
    return on, off


def target_relay(mean: Decimal, currently_on: bool,
                 low: Decimal = LOW, high: Decimal = HIGH) -> bool:
    if mean < low:
        return True
    if mean >= high:
        return False
    return currently_on


class Thermostat:
    def __init__(self, outbox_path: Path, detector_ids: tuple[int, ...], root: Path):
        self.outbox_path = outbox_path
        self.detector_ids = tuple(detector_ids)
        self.root = root
        self.lock = threading.RLock()
        self.enabled = False  # Never resume unattended heating after a reboot.
        self.relay_on: bool | None = None
        self.manual_override = False
        self.socket_error = ""
        self.mean: Decimal | None = None
        self.error = ""
        self.last_check: datetime | None = None
        self.sensor_inputs: dict = {}
        self.socket_meter_before: dict = {}
        self.socket_meter_after: dict = {}
        self.socket_countdown: int | None = None
        self.log_error = ""
        self._log_day: str | None = None
        self.log_dir = root / "data" / "thermostat-log"
        self.settings_path = root / "data" / "thermostat-settings.json"
        self.low, self.high = LOW, HIGH
        self.settings_valid = True
        if self.settings_path.exists():
            try:
                saved = json.loads(self.settings_path.read_text(encoding="utf-8"))
                self.low, self.high = validate_thresholds(saved["on_below"], saved["off_at"])
            except (OSError, ValueError, KeyError, TypeError):
                self.settings_valid = False
                self.error = "Настройки порогов повреждены; сохраните их заново"

    def status(self) -> dict:
        with self.lock:
            return {"enabled": self.enabled, "relay_on": self.relay_on,
                    "manual_override": self.manual_override,
                    "socket_error": self.socket_error,
                    "mean": str(self.mean) if self.mean is not None else None,
                    "on_below": str(self.low), "off_at": str(self.high),
                    "error": self.error,
                    "log_error": self.log_error,
                    "last_check": self.last_check.isoformat() if self.last_check else None}

    def _record(self, event: str, now: datetime, **details) -> None:
        """Append one structured record without interrupting relay safety logic."""
        record = {
            "schema": 1, "at": now.isoformat(), "event": event,
            "enabled": self.enabled, "manual_override": self.manual_override,
            "on_below_c": str(self.low), "off_at_c": str(self.high),
            "sensors": self.sensor_inputs,
            "mean_c": str(self.mean) if self.mean is not None else None,
            "relay_after": self.relay_on,
            "meter_dps_before": self.socket_meter_before,
            "meter_dps_after": self.socket_meter_after,
            "countdown_after_s": self.socket_countdown,
            "error": self.error or self.socket_error or None,
            **details,
        }
        try:
            self.log_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
            day = now.date().isoformat()
            if day != self._log_day:
                cutoff = (now.date() - timedelta(days=LOG_DAYS - 1)).isoformat()
                for old in self.log_dir.glob("????-??-??.jsonl"):
                    if old.stem < cutoff:
                        old.unlink()
                self._log_day = day
            path = self.log_dir / f"{day}.jsonl"
            payload = (json.dumps(record, ensure_ascii=False, separators=(",", ":")) + "\n").encode()
            fd = os.open(path, os.O_CREAT | os.O_WRONLY | os.O_APPEND, 0o600)
            try:
                os.write(fd, payload)
            finally:
                os.close(fd)
            self.log_error = ""
        except (OSError, TypeError, ValueError) as exc:
            self.log_error = f"Журнал автоматики недоступен: {type(exc).__name__}"
            print(self.log_error, file=sys.stderr)

    def set_thresholds(self, low: str, high: str) -> None:
        on, off = validate_thresholds(low, high)
        with self.lock:
            self.settings_path.parent.mkdir(parents=True, exist_ok=True)
            temp = self.settings_path.with_suffix(".json.tmp")
            fd = os.open(temp, os.O_CREAT | os.O_TRUNC | os.O_WRONLY, 0o600)
            with os.fdopen(fd, "w", encoding="utf-8") as file:
                json.dump({"on_below": str(on), "off_at": str(off)}, file)
                file.write("\n")
            os.replace(temp, self.settings_path)
            if os.name == "posix":
                os.chmod(self.settings_path, 0o600)
            self.low, self.high = on, off
            self.settings_valid = True
            self.error = ""
            self._record("thresholds_changed", datetime.now(timezone.utc))
            if self.enabled:
                self._tick_locked(datetime.now(timezone.utc))

    def _plug(self, action: str) -> bool:
        python = self.root / "data" / "smartlife-venv" / "bin" / "python"
        script = self.root / "scripts" / "thermostat_relay.py"
        result = subprocess.run([str(python), str(script), action], cwd=self.root,
                                capture_output=True, text=True, timeout=9, check=False)
        if result.returncode:
            raise OSError("розетка не подтвердила команду")
        try:
            payload = json.loads(result.stdout)
            if type(payload["relay_on"]) is not bool:
                raise ValueError
            self.socket_meter_before = payload.get("meter_dps_before") or {}
            self.socket_meter_after = payload.get("meter_dps_after") or {}
            self.socket_countdown = payload.get("countdown")
            return payload["relay_on"]
        except (ValueError, KeyError, TypeError):
            raise OSError("неверный ответ розетки") from None

    def _mean(self, now: datetime) -> Decimal:
        from .monitor import _local_measurements
        rows, _ = _local_measurements(self.outbox_path, since=now - MAX_READING_AGE)
        self.sensor_inputs = sensor_snapshot(rows, self.detector_ids, now)
        return physical_mean(rows, self.detector_ids, now=now)

    def _observe_socket_locked(self) -> None:
        """Record external changes while Pi does not own the relay."""
        before = self.relay_on
        try:
            actual = self._plug("status")
        except (OSError, subprocess.TimeoutExpired):
            self.relay_on = None
            self.socket_error = "Состояние розетки недоступно"
            if before is not None:
                self._record("socket_unavailable", datetime.now(timezone.utc),
                             relay_before=before, command=None)
            return
        self.socket_error = ""
        if actual != self.relay_on:
            if actual or self.manual_override:
                self.manual_override = True
            self.relay_on = actual
            self._record("socket_observed", datetime.now(timezone.utc),
                         relay_before=before, socket_before=actual,
                         command=None, reason="external_or_initial_state")

    def observe_socket(self) -> None:
        with self.lock:
            if not self.enabled:
                self._observe_socket_locked()

    def _release_external_locked(self, actual: bool) -> None:
        previous = self.relay_on
        self.enabled = False
        self.mean = None
        self.relay_on = actual
        self.manual_override = True
        self.socket_error = ""
        self.error = "Розетка переключена вне автоматики; Pi не управляет ей"
        self._record("external_switch", datetime.now(timezone.utc),
                     relay_before=previous, socket_before=actual, command=None,
                     reason="manual_override")

    def set_enabled(self, enabled: bool) -> None:
        with self.lock:
            if not enabled:
                if not self.enabled:
                    self._observe_socket_locked()
                    return
                try:
                    actual = self._plug("status")
                    self.socket_error = ""
                    if self.relay_on is not None and actual != self.relay_on:
                        self._release_external_locked(actual)
                        return
                except (OSError, subprocess.TimeoutExpired):
                    pass
                self.enabled = False
                self.mean = None
                self.manual_override = False
                try:
                    self.relay_on = self._plug("off")
                    self.error = ""
                    self.socket_error = ""
                except (OSError, subprocess.TimeoutExpired):
                    self.relay_on = None
                    self.error = "Не удалось подтвердить выключение; проверьте розетку в Smart Life"
                    self.socket_error = "Состояние розетки недоступно"
                self._record("disabled", datetime.now(timezone.utc),
                             command="off", reason="user_request")
                return
            if self.enabled:
                # A repeated enable request must keep the active hysteresis phase.
                self._tick_locked(datetime.now(timezone.utc))
                return
            # Validate measurements before taking ownership of the socket.
            if not self.settings_valid:
                raise ValueError("сначала сохраните корректные пороги")
            self.mean = self._mean(datetime.now(timezone.utc))
            self.enabled = True
            self.manual_override = False
            self.error = ""
            # Start from an unknown relay state; the first tick verifies the
            # socket and applies the explicit-start rule.
            self.relay_on = None
            self._tick_locked(datetime.now(timezone.utc), force_on=True)

    def resume_tracking(self, expected_relay_on: bool) -> None:
        """Restore a confirmed control phase after a deliberate monitor restart."""
        with self.lock:
            if self.enabled or self.manual_override or not self.settings_valid:
                raise ValueError("нельзя восстановить текущий режим")
            now = datetime.now(timezone.utc)
            self.mean = self._mean(now)
            actual = self._plug("status")
            if actual != expected_relay_on:
                raise ValueError("состояние розетки изменилось после перезапуска")
            self.relay_on = actual
            self.enabled = True
            self.error = ""
            self._record("tracking_resumed", now, socket_before=actual,
                         reason="confirmed_previous_phase")
            self._tick_locked(now)

    def tick(self) -> None:
        with self.lock:
            if self.enabled:
                self._tick_locked(datetime.now(timezone.utc))
            else:
                self._observe_socket_locked()

    def _tick_locked(self, now: datetime, *, force_on: bool = False) -> None:
        self.last_check = now
        relay_before = self.relay_on
        socket_before = None
        desired = None
        command = None
        reason = None
        self.sensor_inputs = {}
        self.socket_meter_before = {}
        self.socket_meter_after = {}
        self.socket_countdown = None
        try:
            actual = self._plug("status")
            socket_before = actual
            self.socket_error = ""
            if self.relay_on is not None and actual != self.relay_on:
                self._release_external_locked(actual)
                reason = "external_switch"
                return
            self.mean = self._mean(now)
            # The user's explicit start begins heating below the upper limit.
            # Later checks use the previous confirmed relay state for hysteresis.
            desired = (self.mean < self.high if force_on else
                       target_relay(self.mean, self.relay_on is True, self.low, self.high))
            reason = ("explicit_start" if force_on else
                      "below_lower_limit" if self.mean < self.low else
                      "at_or_above_upper_limit" if self.mean >= self.high else
                      "hold_previous_state")
            if desired:
                # 'on' also resets and verifies the socket's 120-second countdown.
                command = "on"
                self.relay_on = self._plug("on")
                if not self.relay_on:
                    raise OSError("розетка не включилась")
            else:
                command = "off" if actual else None
                self.relay_on = self._plug("off") if actual else False
            self.error = ""
        except (OSError, ValueError, subprocess.TimeoutExpired) as exc:
            reason = "sensor_or_socket_error"
            self.enabled = False
            self.manual_override = False
            self.error = str(exc)
            self.relay_on = None
            try:
                command = "off"
                self.relay_on = self._plug("off")
                self.socket_error = ""
            except (OSError, subprocess.TimeoutExpired):
                self.error += "; выключение не подтверждено, проверьте Smart Life"
                self.socket_error = "Состояние розетки недоступно"
        finally:
            self._record("tick", now, relay_before=relay_before,
                         socket_before=socket_before, desired_relay=desired,
                         command=command, reason=reason, force_on=force_on)

    def run(self) -> None:
        def loop():
            while True:
                threading.Event().wait(20)
                self.tick()
        threading.Thread(target=loop, name="thermostat", daemon=True).start()
