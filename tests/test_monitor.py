import json
import tempfile
import unittest
from datetime import datetime, timezone
from decimal import Decimal
from pathlib import Path

from radiation_pi.config import Config
from radiation_pi.monitor import active_network_channel, control_start_error, format_riga_time, monitor_snapshot, prepare_reboot, read_smoke_cache, render_page, station_snapshot, temperature_average
from radiation_pi.outbox import Outbox
from test_emulator import config


class MonitorTests(unittest.TestCase):
    def test_control_error_explains_sensor_failure_and_escapes_text(self):
        page = control_start_error('датчик <SENSOR> отсутствует', relay_on=False).decode('utf-8')
        self.assertIn('датчик &lt;SENSOR&gt; отсутствует', page)
        self.assertIn('Слежение не включено', page)
        self.assertIn('Розетка выключена', page)
        self.assertNotIn('<SENSOR>', page)
        manual = control_start_error('нет датчика', relay_on=True).decode('utf-8')
        self.assertIn('верхний порог не действует', manual)
        unknown = control_start_error('нет датчика', relay_on=None).decode('utf-8')
        self.assertIn('Состояние розетки неизвестно', unknown)

    def test_public_monitor_labels_manual_relay_control(self):
        snapshot = {"station": {"name": "Pi", "status": "ONLINE"},
                    "heartbeat": None, "detectors": [], "latest": {},
                    "temperature_detector_ids": (),
                    "thermostat": {"enabled": False, "manual_override": True,
                                   "relay_on": True, "on_below": "17", "off_at": "21"}}
        page = render_page(snapshot).decode("utf-8")
        self.assertIn("Ручное управление", page)
        self.assertIn("Реле: Включено", page)
        self.assertIn("Pi не применяет температурные пороги", page)

    def test_reboot_requires_confirmed_socket_off(self):
        class FakeThermostat:
            def __init__(self, relay_on, error=""):
                self.relay_on = relay_on
                self.error = error
                self.disabled = False

            def set_enabled(self, enabled):
                self.disabled = enabled is False

            def status(self):
                return {"relay_on": self.relay_on, "error": self.error}

        safe = FakeThermostat(False)
        prepare_reboot(safe)
        self.assertTrue(safe.disabled)
        safe_with_sensor_error = FakeThermostat(False, "датчик недоступен")
        prepare_reboot(safe_with_sensor_error)
        self.assertTrue(safe_with_sensor_error.disabled)
        for relay_on, error in [(None, ""), (True, "")]:
            unsafe = FakeThermostat(relay_on, error)
            with self.assertRaises(RuntimeError):
                prepare_reboot(unsafe)
            self.assertTrue(unsafe.disabled)

    def test_network_channel_uses_lowest_metric_default_route(self):
        header = "Iface Destination Gateway Flags RefCnt Use Metric Mask MTU Window IRTT\n"
        wifi = "wlan0 00000000 01C8A8C0 0003 0 0 600 00000000 0 0 0\n"
        wire = "eth0 00000000 01C8A8C0 0003 0 0 100 00000000 0 0 0\n"
        self.assertEqual(active_network_channel(header + wifi + wire), "Ethernet")
        self.assertEqual(active_network_channel(header + wifi), "Wi-Fi")
        self.assertEqual(active_network_channel(header), "Нет сети")

    def test_smoke_cache_marks_old_reading_stale(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "smoke.json"
            path.write_text(json.dumps({"last_success": "2026-12-12T10:00:00Z",
                                        "online": True, "smoke": "normal", "battery_percentage": 84}))
            self.assertFalse(read_smoke_cache(path, now=datetime(2026, 12, 12, 10, 5, tzinfo=timezone.utc))["stale"])
            self.assertTrue(read_smoke_cache(path, now=datetime(2026, 12, 12, 10, 11, tzinfo=timezone.utc))["stale"])

    def test_smoke_section_does_not_show_stale_normal_as_current(self):
        snapshot = {"station": {"name": "Pi", "status": "ONLINE"},
                    "heartbeat": None, "detectors": [], "latest": {},
                    "temperature_detector_ids": (), "smoke": {"stale": True,
                    "smoke": "normal", "battery_percentage": 84}}
        page = render_page(snapshot).decode("utf-8")
        self.assertIn("Smoke Detector", page)
        self.assertIn("Нет свежих данных", page)
        self.assertNotIn("Дым: <strong>Норма</strong>", page)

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
        snapshot["smoke"] = {"smoke": "normal", "temper_alarm": False,
                             "battery_percentage": 84, "online": True, "stale": False}
        page = render_page(snapshot).decode("utf-8")
        self.assertIn("Тревога вскрытия корпуса: Нет", page)
        self.assertNotIn("Температурная тревога", page)
        snapshot["latest"][7]["source"] = "EMULATOR"
        self.assertIn("— (нужны показания обоих датчиков)", render_page(snapshot).decode("utf-8"))

    def test_offline_monitor_uses_local_history_after_sent_message_is_removed(self):
        with tempfile.TemporaryDirectory() as directory:
            settings = Config(**{**config().__dict__, "detector_ids": (),
                                 "temperature_detector_ids": (6, 7),
                                 "outbox_path": Path(directory) / "outbox.sqlite3"})
            now = datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")
            with Outbox(settings.outbox_path, station_id=settings.station_id,
                        server_url=settings.server_url) as outbox:
                for detector_id, value in ((6, 17), (7, 25)):
                    body = json.dumps({"detectorId": detector_id, "value": value,
                                       "unit": "°C", "source": "SENSOR",
                                       "measuredAt": now}).encode()
                    item = outbox.enqueue("measurement", str(detector_id), body)
                    if detector_id == 6:
                        outbox.acknowledge(item.id)
            def unavailable(_url):
                raise OSError("server offline")
            snapshot = monitor_snapshot(settings, fetch=unavailable)
            self.assertTrue(snapshot["local_mode"])
            self.assertEqual(snapshot["queued"], 1)
            self.assertEqual(set(snapshot["latest"]), {6, 7})
            page = render_page(snapshot).decode("utf-8")
            self.assertIn("Центральный сервер недоступен", page)
            self.assertIn("21.00 °C", page)
            self.assertIn("В очереди отправки: 1", page)


if __name__ == "__main__":
    unittest.main()
