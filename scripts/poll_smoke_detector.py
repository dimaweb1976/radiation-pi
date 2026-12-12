"""Poll one Smart Life smoke detector and atomically cache public status fields."""

from __future__ import annotations

import json
import os
from datetime import datetime, timezone
from pathlib import Path
import sys

import tinytuya


ROOT = Path(__file__).resolve().parents[1]
CONFIG = ROOT / "data" / "smartlife-wizard" / "tinytuya.json"
CACHE = ROOT / "data" / "smoke-status.json"
DEVICE_ID = "bfd6692c8de6d20b38k0uh"


def main() -> int:
    now = datetime.now(timezone.utc).isoformat()
    try:
        previous = json.loads(CACHE.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        previous = {}
    result = {key: previous[key] for key in (
        "last_success", "online", "smoke", "temper_alarm", "battery_percentage"
    ) if key in previous}
    result["last_checked"] = now
    result["poll_error"] = True
    try:
        if CONFIG.stat().st_mode & 0o077:
            raise ValueError("cloud credentials are not private")
        cloud = tinytuya.Cloud(configFile=str(CONFIG))
        response = cloud.getstatus(DEVICE_ID)
        if response.get("success") is not True or not isinstance(response.get("result"), list):
            raise ValueError("cloud status request failed")
        values = {row.get("code"): row.get("value") for row in response["result"]
                  if isinstance(row, dict)}
        if values.get("smoke_sensor_status") is None:
            raise ValueError("smoke status is missing")
        result.update(last_success=now,
                      online=cloud.getconnectstatus(DEVICE_ID) is True,
                      smoke=values["smoke_sensor_status"],
                      temper_alarm=values.get("temper_alarm"),
                      battery_percentage=values.get("battery_percentage"),
                      poll_error=False)
    except Exception:
        # Keep the previous observation, but mark the new poll as failed.
        pass
    CACHE.parent.mkdir(parents=True, exist_ok=True)
    temp = CACHE.with_suffix(".json.tmp")
    fd = os.open(temp, os.O_CREAT | os.O_TRUNC | os.O_WRONLY, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as file:
        json.dump(result, file)
    os.replace(temp, CACHE)
    os.chmod(CACHE, 0o600)
    print("Smoke status updated" if not result["poll_error"] else "Smoke status poll failed")
    return 0 if not result["poll_error"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
