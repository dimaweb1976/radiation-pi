import unittest
import json
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path
import tempfile

from radiation_pi.thermostat import (Thermostat, physical_mean, sensor_snapshot,
                                     target_relay, validate_thresholds)


class FakeThermostat(Thermostat):
    def __init__(self, root=Path("unused")):
        super().__init__(Path("unused"), (6, 7), root)
        self.fake_mean = Decimal("15")
        self.plug_on = False
        self.actions = []
        self.records = []

    def _record(self, event, now, **details):
        self.records.append((event, details))

    def _mean(self, now):
        if self.fake_mean is None:
            raise ValueError("датчик отсутствует")
        return self.fake_mean

    def _plug(self, action):
        self.actions.append(action)
        if action == "on":
            self.plug_on = True
        elif action == "off":
            self.plug_on = False
        return self.plug_on


class ThermostatTests(unittest.TestCase):
    def setUp(self):
        self.now = datetime(2026, 12, 12, 12, 0, tzinfo=timezone.utc)
        self.rows = [
            {"detectorId": 6, "value": 15, "unit": "°C", "source": "SENSOR",
             "measuredAt": (self.now - timedelta(seconds=20)).isoformat()},
            {"detectorId": 7, "value": 16, "unit": "°C", "source": "SENSOR",
             "measuredAt": (self.now - timedelta(seconds=20)).isoformat()},
        ]

    def test_requires_two_fresh_physical_readings(self):
        self.assertEqual(physical_mean(self.rows, (6, 7), now=self.now), Decimal("15.50"))
        for bad in ("EMULATOR", "UNKNOWN"):
            self.rows[1]["source"] = bad
            with self.assertRaisesRegex(ValueError, "эмулятора"):
                physical_mean(self.rows, (6, 7), now=self.now)
        self.rows[1]["source"] = "SENSOR"
        self.rows[1]["measuredAt"] = (self.now - timedelta(minutes=2)).isoformat()
        with self.assertRaisesRegex(ValueError, "устарело"):
            physical_mean(self.rows, (6, 7), now=self.now)

    def test_latest_emulator_does_not_fall_back_to_old_sensor(self):
        old = dict(self.rows[0], measuredAt=(self.now - timedelta(seconds=40)).isoformat())
        self.rows[0]["source"] = "EMULATOR"
        with self.assertRaisesRegex(ValueError, "эмулятора"):
            physical_mean([old] + self.rows, (6, 7), now=self.now)

    def test_log_captures_sensor_inputs_and_decision_without_credentials(self):
        snapshot = sensor_snapshot(self.rows, (6, 7), self.now)
        self.assertEqual(snapshot["6"]["value_c"], 15)
        self.assertEqual(snapshot["6"]["age_seconds"], 20)
        with tempfile.TemporaryDirectory() as directory:
            controller = Thermostat(Path("unused"), (6, 7), Path(directory))
            controller.sensor_inputs = snapshot
            controller.mean = Decimal("15.50")
            controller._record("tick", self.now, relay_before=False,
                               socket_before=False, desired_relay=True,
                               command="on", reason="below_lower_limit")
            path = Path(directory) / "data" / "thermostat-log" / "2026-12-12.jsonl"
            row = json.loads(path.read_text(encoding="utf-8").splitlines()[0])
            self.assertEqual(row["sensors"]["7"]["value_c"], 16)
            self.assertEqual(row["command"], "on")
            self.assertEqual(row["mean_c"], "15.50")
            self.assertNotIn("local_key", row)

    def test_tick_records_hysteresis_and_sensor_failure(self):
        controller = FakeThermostat()
        controller.fake_mean = Decimal("15")
        controller.set_enabled(True)
        self.assertEqual(controller.records[-1][1]["reason"], "explicit_start")
        controller.fake_mean = Decimal("18")
        controller.tick()
        self.assertEqual(controller.records[-1][1]["command"], "off")
        self.assertEqual(controller.records[-1][1]["reason"], "at_or_above_upper_limit")
        controller.fake_mean = None
        controller.tick()
        self.assertEqual(controller.records[-1][1]["reason"], "sensor_or_socket_error")

    def test_resume_preserves_off_phase_in_hysteresis_band(self):
        with tempfile.TemporaryDirectory() as directory:
            controller = FakeThermostat(Path(directory))
            controller.set_thresholds("14", "16")
            controller.fake_mean = Decimal("15")
            controller.resume_tracking(False)
            self.assertTrue(controller.enabled)
            self.assertFalse(controller.relay_on)
            self.assertNotIn("on", controller.actions)
            controller.fake_mean = Decimal("13.9")
            controller.tick()
            self.assertTrue(controller.relay_on)

    def test_resume_rejects_changed_socket_state(self):
        controller = FakeThermostat()
        controller.plug_on = True
        with self.assertRaisesRegex(ValueError, "изменилось"):
            controller.resume_tracking(False)
        self.assertFalse(controller.enabled)

    def test_hysteresis_thresholds(self):
        self.assertTrue(target_relay(Decimal("15.99"), False))
        self.assertFalse(target_relay(Decimal("16.00"), False))
        self.assertTrue(target_relay(Decimal("17.99"), True))
        self.assertFalse(target_relay(Decimal("18.00"), True))
        self.assertTrue(target_relay(Decimal("17.4"), False, Decimal("17.5"), Decimal("19")))
        self.assertFalse(target_relay(Decimal("19"), True, Decimal("17.5"), Decimal("19")))

    def test_threshold_validation_and_persistence(self):
        self.assertEqual(validate_thresholds("17,5", "19"), (Decimal("17.5"), Decimal("19")))
        for low, high in (("18", "16"), ("16", "16.9"), ("4", "18"),
                          ("16", "31"), ("16.05", "18"), ("NaN", "18")):
            with self.subTest(low=low, high=high), self.assertRaises(ValueError):
                validate_thresholds(low, high)
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            controller = FakeThermostat(root)
            controller.set_thresholds("17.5", "19")
            restored = FakeThermostat(root)
            self.assertEqual((restored.low, restored.high), (Decimal("17.5"), Decimal("19")))
            self.assertFalse(restored.enabled)

    def test_changing_thresholds_rechecks_active_relay(self):
        with tempfile.TemporaryDirectory() as directory:
            controller = FakeThermostat(Path(directory))
            controller.fake_mean = Decimal("17")
            controller.set_enabled(True)
            self.assertTrue(controller.relay_on)
            controller.set_thresholds("17.5", "19")
            self.assertTrue(controller.relay_on)
            controller.set_thresholds("15", "16")
            self.assertFalse(controller.relay_on)

    def test_running_heater_keeps_latch_when_thresholds_change(self):
        with tempfile.TemporaryDirectory() as directory:
            controller = FakeThermostat(Path(directory))
            controller.fake_mean = Decimal("14")
            controller.set_enabled(True)
            self.assertTrue(controller.relay_on)
            controller.fake_mean = Decimal("17")
            controller.set_thresholds("15", "21")
            self.assertTrue(controller.relay_on)
            controller.set_enabled(True)  # Duplicate enable must not reset the latch.
            self.assertTrue(controller.relay_on)
            controller.fake_mean = Decimal("20.9")
            controller.tick()
            self.assertTrue(controller.relay_on)
            controller.fake_mean = Decimal("21")
            controller.tick()
            self.assertFalse(controller.relay_on)
            controller.fake_mean = Decimal("15")
            controller.tick()
            self.assertFalse(controller.relay_on)
            controller.fake_mean = Decimal("14.9")
            controller.tick()
            self.assertTrue(controller.relay_on)

    def test_controller_switches_and_fails_off_on_sensor_loss(self):
        controller = FakeThermostat()
        controller.set_enabled(True)
        self.assertTrue(controller.status()["relay_on"])
        controller.fake_mean = Decimal("17")
        controller.tick()
        self.assertTrue(controller.status()["relay_on"])
        controller.fake_mean = Decimal("18")
        controller.tick()
        self.assertFalse(controller.status()["relay_on"])
        controller.fake_mean = Decimal("15")
        controller.tick()
        self.assertTrue(controller.status()["relay_on"])
        controller.fake_mean = None
        controller.tick()
        self.assertFalse(controller.status()["relay_on"])
        self.assertFalse(controller.status()["enabled"])

    def test_controller_continues_after_thirty_minutes_below_off_threshold(self):
        controller = FakeThermostat()
        controller.set_enabled(True)
        controller._tick_locked(self.now + timedelta(minutes=31))
        self.assertTrue(controller.status()["relay_on"])
        self.assertTrue(controller.status()["enabled"])
        self.assertEqual(controller.actions[-2:], ["status", "on"])
        controller.fake_mean = Decimal("21")
        controller._tick_locked(self.now + timedelta(minutes=32))
        self.assertFalse(controller.status()["relay_on"])

    def test_explicit_enable_heats_in_band_then_waits_for_lower_threshold(self):
        with tempfile.TemporaryDirectory() as directory:
            controller = FakeThermostat(Path(directory))
            controller.fake_mean = Decimal("20")
            controller.set_thresholds("16", "21")
            controller.set_enabled(True)
            self.assertTrue(controller.enabled)
            self.assertTrue(controller.relay_on)
            controller.fake_mean = Decimal("21")
            controller.tick()
            self.assertFalse(controller.relay_on)
            controller.fake_mean = Decimal("20")
            controller.tick()
            self.assertFalse(controller.relay_on)
            controller.fake_mean = Decimal("15.9")
            controller.tick()
            self.assertTrue(controller.relay_on)

    def test_explicit_enable_at_upper_limit_remains_off(self):
        controller = FakeThermostat()
        controller.fake_mean = Decimal("18")
        controller.plug_on = True
        controller.set_enabled(True)
        self.assertTrue(controller.enabled)
        self.assertFalse(controller.relay_on)
        self.assertFalse(controller.plug_on)

    def test_explicit_enable_requires_valid_sensor_readings(self):
        controller = FakeThermostat()
        controller.fake_mean = None
        with self.assertRaisesRegex(ValueError, "датчик отсутствует"):
            controller.set_enabled(True)
        self.assertFalse(controller.enabled)
        self.assertFalse(controller.plug_on)

    def test_manual_off_stops_tracking_without_reversing_external_change(self):
        controller = FakeThermostat()
        controller.set_enabled(True)
        self.assertTrue(controller.relay_on)
        controller.plug_on = False  # Someone turns it off in Smart Life.
        controller.tick()
        self.assertFalse(controller.enabled)
        self.assertFalse(controller.relay_on)
        self.assertTrue(controller.manual_override)
        self.assertEqual(controller.actions[-1], "status")
        self.assertIn("вне автоматики", controller.error)

    def test_manual_on_stops_tracking_and_remains_on_with_missing_sensor(self):
        controller = FakeThermostat()
        controller.fake_mean = Decimal("18")
        controller.set_enabled(True)
        self.assertFalse(controller.relay_on)
        controller.plug_on = True  # Smart Life or the button switches ON.
        controller.fake_mean = None
        controller.tick()
        self.assertFalse(controller.enabled)
        self.assertTrue(controller.relay_on)
        self.assertTrue(controller.manual_override)
        self.assertEqual(controller.actions[-1], "status")
        controller.tick()  # A failed sensor must not cancel manual control.
        controller.set_enabled(False)
        self.assertTrue(controller.plug_on)
        self.assertNotIn("off", controller.actions[-2:])

    def test_manual_on_is_observed_while_tracking_is_disabled(self):
        with tempfile.TemporaryDirectory() as directory:
            controller = FakeThermostat(Path(directory))
            controller.plug_on = True
            controller.tick()
            self.assertTrue(controller.status()["relay_on"])
            self.assertTrue(controller.status()["manual_override"])
            controller.fake_mean = None
            with self.assertRaisesRegex(ValueError, "датчик отсутствует"):
                controller.set_enabled(True)
            self.assertTrue(controller.plug_on)
            controller.set_thresholds("15", "21")
            self.assertTrue(controller.plug_on)


if __name__ == "__main__":
    unittest.main()
