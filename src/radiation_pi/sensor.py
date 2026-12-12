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
                value = _parse_ds18b20_reading(device.read_text(encoding="ascii"))
                self.source = "SENSOR"
                return value
            except (OSError, ValueError, ArithmeticError):
                pass
        self.source = "EMULATOR"
        return self.emulator.read()


_SCRATCHPAD = r"(?:[0-9a-fA-F]{2} ){8}[0-9a-fA-F]{2}"


def _parse_ds18b20_reading(reading: str) -> Decimal:
    lines = reading.splitlines()
    if len(lines) != 2:
        raise ValueError("invalid DS18B20 response")
    first = re.fullmatch(rf"({_SCRATCHPAD}) : crc=([0-9a-fA-F]{{2}}) YES",
                         lines[0].strip())
    second = re.fullmatch(rf"({_SCRATCHPAD}) t=(-?\d+)", lines[1].strip())
    if first is None or second is None:
        raise ValueError("invalid DS18B20 CRC or temperature")
    scratchpad = bytes.fromhex(first.group(1))
    # Nine zero bytes pass CRC8 but are not a valid powered DS18B20 response.
    if (scratchpad != bytes.fromhex(second.group(1))
            or scratchpad == bytes(9)
            or scratchpad[-1] != int(first.group(2), 16)
            or scratchpad[-1] != _crc8(scratchpad[:8])):
        raise ValueError("invalid DS18B20 scratchpad")
    value = Decimal(int(second.group(2))) / 1000
    if not Decimal("-55") <= value <= Decimal("125"):
        raise ValueError("DS18B20 temperature out of range")
    return value.quantize(Decimal("0.001"))



def _crc8(data: bytes) -> int:
    crc = 0
    for byte in data:
        crc ^= byte
        for _ in range(8):
            crc = (crc >> 1) ^ (0x8c if crc & 1 else 0)
    return crc
