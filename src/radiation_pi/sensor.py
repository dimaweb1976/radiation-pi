"""Contract for a measurement source, whether emulated or physical."""

from __future__ import annotations

from decimal import Decimal
import re
from pathlib import Path
from typing import Protocol

from .emulator import SensorReadError, TemperatureEmulator


class Sensor(Protocol):
    detector_id: int
    unit: str

    def read(self) -> Decimal:
        """Return a value in the sensor's unit or raise SensorReadError."""


class AutoTemperatureSensor:
    """Read one DS18B20 on GPIO4, falling back to a marked emulator."""

    unit = "°C"

    def __init__(self, detector_id: int, *, index: int = 0, seed: int = 1,
                 failure_every: int = 0, address: str | None = None,
                 devices_path: Path = Path("/sys/bus/w1/devices")):
        if index < 0:
            raise ValueError("index must be nonnegative")
        if address is not None and re.fullmatch(r"28-[0-9a-fA-F]{12}", address) is None:
            raise ValueError("invalid 1-Wire address")
        self.detector_id = detector_id
        self.index = index
        self.address = address.lower() if address else None
        self.devices_path = devices_path
        self.emulator = TemperatureEmulator(detector_id, seed=seed,
                                             failure_every=failure_every)
        self.source = "EMULATOR"

    def read(self) -> Decimal:
        if self.address is not None:
            device = self.devices_path / self.address / "w1_slave"
        else:
            devices = sorted(self.devices_path.glob("28-*/w1_slave"))
            device = devices[self.index] if self.index < len(devices) else None
        if device is not None:
            try:
                lines = device.read_text(encoding="ascii").splitlines()
                if len(lines) != 2 or not lines[0].strip().endswith("YES"):
                    raise ValueError("invalid DS18B20 CRC")
                marker = lines[1].rfind("t=")
                if marker < 0:
                    raise ValueError("missing DS18B20 temperature")
                value = Decimal(lines[1][marker + 2:]) / 1000
                if not value.is_finite() or not Decimal("-55") <= value <= Decimal("125"):
                    raise ValueError("DS18B20 temperature out of range")
                self.source = "SENSOR"
                return value.quantize(Decimal("0.001"))
            except (OSError, ValueError, ArithmeticError):
                pass
        self.source = "EMULATOR"
        return self.emulator.read()
