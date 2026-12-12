import unittest
from datetime import datetime, timezone
from decimal import Decimal

from radiation_pi.monitor import format_riga_time, render_page, station_snapshot, temperature_average
from test_emulator import config


class MonitorTests(unittest.TestCase):
    def test_riga_time_uses_winter_and_summer_offsets(self):
        self.assertEqual(format_riga_time("2026-11-22T09:25:04Z"), "22.11.2026 11:25:04")
        self.assertEqual(format_riga_time("2026-07-22T09:25:04Z"), "22.07.2026 12:25:04")

    def test_only_configured_station_is_rendered_and_html_is_escaped(self):
        routes = {
            "/api/stations": [
                {"id": 1, "name": "Pi <test>", "status": "ONLINE", "lastSeen": "2026-11-15T10:00:00Z"},
                {"id": 2, "name": "Other", "status": "OFFLINE"},
            ],
            "/api/detectors": [
                {"id": 4, "name": "Probe <script>", "type": "Temperature", "station": {"id": 1}},
                {"id": 5, "name": "Other probe", "type": "Dose", "station": {"id": 2}},
            ],
            "/api/measurements/latest": [
                {"id": 3, "detector": {"id": 5}, "value": 99, "unit": "uSv/h"},
                {"id": 2, "detector": {"id": 4}, "value": 21.5, "unit": "°C", "source": "SENSOR", "createdAt": "2026-11-15T10:00:00Z"},
                {"id": 1, "detector": {"id": 4}, "value": 20.0, "unit": "°C"},
            ],
            "/api/heartbeat/latest": [
                {"station": {"id": 2}, "cpuTemp": 90},
                {"station": {"id": 1}, "cpuTemp": 42, "freeDiskGb": 14, "memoryPercent": 31},
            ],
        }
        snapshot = station_snapshot(config(), fetch=lambda url: routes[url.removeprefix(config().server_url)])
        page = render_page(snapshot).decode("utf-8")
        self.assertIn("Pi &lt;test&gt;", page)
        self.assertIn("Probe &lt;script&gt;", page)
        self.assertIn("21.5 °C", page)
        self.assertIn("Датчик", page)
        self.assertNotIn("Other probe", page)
        self.assertNotIn("99 uSv/h", page)
        self.assertNotIn("20.0 °C", page)
        self.assertNotIn("test-token", page)

    def test_missing_station_fails_closed(self):
        with self.assertRaisesRegex(ValueError, "configured station"):
            station_snapshot(config(), fetch=lambda url: [])

    def test_hourly_average_uses_only_recent_physical_temperatures(self):
        now = datetime(2026, 12, 12, 10, 0, tzinfo=timezone.utc)
        rows = [
            {"value": 20, "unit": "°C", "source": "SENSOR", "measuredAt": "2026-12-12T09:10:00Z"},
            {"value": 22, "unit": "°C", "source": "SENSOR", "measuredAt": "2026-12-12T09:50:00Z"},
            {"value": 99, "unit": "°C", "source": "EMULATOR", "measuredAt": "2026-12-12T09:45:00Z"},
            {"value": 10, "unit": "°C", "source": "SENSOR", "measuredAt": "2026-12-12T08:59:59Z"},
            {"value": 30, "unit": "°C", "source": "SENSOR", "measuredAt": "2026-12-12T10:01:00Z"},
        ]
        self.assertEqual(temperature_average(rows, now=now), Decimal("21.00"))
        self.assertIsNone(temperature_average(rows[2:], now=now))

    def test_temperature_summary_requires_two_physical_readings(self):
        snapshot = {
            "station": {"name": "Pi", "status": "ONLINE"}, "heartbeat": None,
            "detectors": [{"id": 6, "name": "DS18B20", "type": "Temperature"},
                          {"id": 7, "name": "DS18B20 2", "type": "Temperature"}],
            "temperature_detector_ids": (6, 7),
            "latest": {6: {"value": 17.437, "unit": "°C", "source": "SENSOR"},
                       7: {"value": 24.812, "unit": "°C", "source": "SENSOR"}},
            "hourly": {6: Decimal("18.25"), 7: Decimal("24.50")},
        }
        page = render_page(snapshot).decode("utf-8")
        self.assertIn("Ср.темп/1ч", page)
        self.assertIn("18.25 °C", page)
        self.assertIn("24.50 °C", page)
        self.assertIn("21.12 °C", page)
        snapshot["latest"][7]["source"] = "EMULATOR"
        self.assertIn("— (нужны показания обоих датчиков)", render_page(snapshot).decode("utf-8"))


if __name__ == "__main__":
    unittest.main()
