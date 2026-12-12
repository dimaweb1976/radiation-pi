"""Read-only diagnostics for one Smart Life / Tuya plug.

No relay-control methods are used by this tool.
"""

from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import socket
import sys


DEFAULT_ADDRESS = "192.168.200.129"
DEFAULT_CONFIG = Path(__file__).resolve().parents[1] / "data" / "smartlife.local.json"


def probe(address: str) -> int:
    try:
        with socket.create_connection((address, 6668), timeout=3):
            print(f"{address}:6668 reachable (Tuya LAN port)")
        return 0
    except OSError as exc:
        print(f"{address}:6668 unavailable: {exc}", file=sys.stderr)
        return 2


def read_config(path: Path) -> dict:
    if os.name == "posix" and path.stat().st_mode & 0o077:
        raise ValueError(f"{path} is readable by others; run: chmod 600 {path}")
    config = json.loads(path.read_text(encoding="utf-8"))
    for field in ("device_id", "local_key", "address", "version"):
        if not config.get(field):
            raise ValueError(f"Missing {field} in {path}")
    if config["version"] not in (3.1, 3.2, 3.3, 3.4, 3.5):
        raise ValueError("version must be 3.1, 3.2, 3.3, 3.4 or 3.5")
    return config


def status(path: Path) -> int:
    try:
        config = read_config(path)
        import tinytuya
    except (OSError, ValueError, json.JSONDecodeError, ImportError) as exc:
        print(f"Configuration error: {exc}", file=sys.stderr)
        return 1

    device = tinytuya.OutletDevice(
        dev_id=config["device_id"],
        address=config["address"],
        local_key=config["local_key"],
        version=config["version"],
        connection_timeout=3,
        connection_retry_limit=1,
    )
    try:
        response = device.status()
    except Exception as exc:
        print(f"Status request failed: {type(exc).__name__}: {exc}", file=sys.stderr)
        return 2
    if not isinstance(response, dict) or "dps" not in response:
        print(f"Device did not return data points: {response}", file=sys.stderr)
        return 2
    print(json.dumps({"address": config["address"], "dps": response["dps"]}, ensure_ascii=False))
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description="Read-only Smart Life plug diagnostics")
    parser.add_argument("action", choices=("probe", "status"))
    parser.add_argument("--address", default=DEFAULT_ADDRESS, help="plug LAN address for probe")
    parser.add_argument("--config", type=Path, default=DEFAULT_CONFIG)
    args = parser.parse_args()
    return probe(args.address) if args.action == "probe" else status(args.config)


if __name__ == "__main__":
    raise SystemExit(main())
