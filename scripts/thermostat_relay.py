"""Control only the configured test socket over LAN, with a hardware auto-off timer."""

import json
import sys
from pathlib import Path

import tinytuya

ROOT = Path(__file__).resolve().parents[1]
CONFIG = ROOT / "data" / "smartlife.local.json"
EXPECTED_ID = "bf4185c0089ee64dd9vlln"
COUNTDOWN_SECONDS = 120
METER_DPS = ("17", "18", "19", "20")


def meter_values(dps):
    # Keep raw Tuya units: scaling differs between socket models.
    return {key: dps[key] for key in METER_DPS
            if type(dps.get(key)) in (int, float)}


def read_status(device):
    response = device.status()
    dps = response.get("dps") if isinstance(response, dict) else None
    if not isinstance(dps, dict) or type(dps.get("1")) is not bool:
        raise ValueError("socket status unavailable")
    return dps


def main(action):
    if action not in {"status", "on", "off"}:
        raise ValueError("invalid action")
    if CONFIG.stat().st_mode & 0o077:
        raise ValueError("private socket configuration has unsafe permissions")
    config = json.loads(CONFIG.read_text(encoding="utf-8"))
    if config.get("device_id") != EXPECTED_ID:
        raise ValueError("unexpected socket identity")
    device = tinytuya.OutletDevice(
        config["device_id"], config["address"], config["local_key"],
        version=config["version"], connection_timeout=3,
        connection_retry_limit=1)
    before = read_status(device)
    if action == "on":
        # This model clears DPS 9 when switched ON, so arm it immediately after.
        try:
            if not before["1"]:
                device.set_status(True, 1)
            device.set_value(9, COUNTDOWN_SECONDS)
            after = read_status(device)
            if after["1"] is not True or type(after.get("9")) is not int or after["9"] < 60:
                raise ValueError("relay or auto-off timer was not confirmed")
        except Exception:
            try:
                device.set_status(False, 1)
            finally:
                raise
    elif action == "off":
        if before["1"]:
            device.set_status(False, 1)
        after = read_status(device)
        if after["1"] is not False:
            raise ValueError("relay did not turn off")
    else:
        after = before
    print(json.dumps({"relay_on": after["1"], "countdown": after.get("9"),
                      "meter_dps_before": meter_values(before),
                      "meter_dps_after": meter_values(after)}))


if __name__ == "__main__":
    try:
        main(sys.argv[1] if len(sys.argv) == 2 else "")
    except Exception as error:
        print(f"socket operation failed: {type(error).__name__}", file=sys.stderr)
        raise SystemExit(1)
