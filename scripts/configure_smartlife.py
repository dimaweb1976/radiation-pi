"""Import one TinyTuya wizard key into the read-only plug diagnostic config."""

import json
import os
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DEVICE_ID = "bf4185c0089ee64dd9vlln"
source = ROOT / "data" / "smartlife-wizard" / "devices.json"
target = ROOT / "data" / "smartlife.local.json"

if source.stat().st_mode & 0o077:
    raise SystemExit("Wizard file is not private; run chmod 600 on it first")
devices = json.loads(source.read_text(encoding="utf-8"))
if not isinstance(devices, list):
    raise SystemExit("Unexpected devices.json format")
matches = [item for item in devices if item.get("id") == DEVICE_ID]
if len(matches) != 1 or not matches[0].get("key"):
    raise SystemExit("Device or local key not found in wizard file")
config = {
    "device_id": DEVICE_ID,
    "local_key": matches[0]["key"],
    "address": "192.168.200.129",
    "version": 3.3,
}
fd = os.open(target, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
with os.fdopen(fd, "w", encoding="utf-8") as file:
    json.dump(config, file)
    file.write("\n")
print("Private Smart Life configuration created; key not displayed")
