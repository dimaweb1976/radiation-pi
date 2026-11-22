"""Seed only the fresh H2 HTTPS test server, with certificate verification."""

import argparse
import json
import ssl
from urllib.request import Request, urlopen


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--address", default="192.168.200.105")
    parser.add_argument("--certificate", default="data/lan-https/server.crt")
    args = parser.parse_args()
    base = f"https://{args.address}:18443"
    context = ssl.create_default_context(cafile=args.certificate)

    def request(path: str, body: dict | None = None):
        headers = {"Accept": "application/json"}
        data = None
        if body is not None:
            data = json.dumps(body).encode("utf-8")
            headers.update({"Content-Type": "application/json",
                            "Authorization": "Bearer pi-integration-admin-token-only"})
        with urlopen(Request(base + path, data=data, headers=headers),
                     context=context, timeout=5) as response:
            return json.load(response)

    if request("/api/stations"):
        raise SystemExit("Test database is not empty; restart this H2 server before seeding.")
    station = request("/api/stations", {"name": "Pi Emulator Test Station",
                                        "location": "Riga test position",
                                        "ipAddress": "192.168.200.108",
                                        "latitude": 56.950000,
                                        "longitude": 24.100000})
    dose = request("/api/detectors", {"name": "Pi Emulator Dose Rate",
                                       "location": "Test", "type": "Gamma Dose Rate",
                                       "stationId": station["id"]})
    temperature = request("/api/detectors", {"name": "Pi Emulator DS18B20",
                                              "location": "Test", "type": "Temperature",
                                              "stationId": station["id"]})
    if (station["id"], dose["id"], temperature["id"]) != (1, 1, 2):
        raise SystemExit("Unexpected test IDs; check the H2 server before running Pi.")
    print("Test station 1, dose-rate detector 1, temperature detector 2 created.")


if __name__ == "__main__":
    main()
