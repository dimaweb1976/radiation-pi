import contextlib
import io
import json
import tempfile
import unittest
from decimal import Decimal
from pathlib import Path
from unittest.mock import patch

from radiation_pi.cli import main
from radiation_pi.client import DeliveryError
from radiation_pi.config import Config
from radiation_pi.emulator import DoseRateEmulator, SensorReadError, TemperatureEmulator
from radiation_pi.runner import SimulatorRunner
from radiation_pi.sensor import AutoTemperatureSensor


class FakeClock:
    def __init__(self):
        self.now = 0.0

    def monotonic(self):
        return self.now

    def sleep(self, seconds):
        self.now += seconds


def config():
    return Config(
        server_url="http://127.0.0.1:8080", station_id=1,
        detector_ids=(4,), unit="uSv/h",
        measurement_interval_seconds=5,
        heartbeat_interval_seconds=3,
        request_timeout_seconds=1,
        outbox_path=Path("data/outbox.sqlite3"), token="test-token",
    )


class FakeClient:
    def __init__(self):
        self.measurements = []
        self.heartbeats = []

    def send_measurement(self, message):
        self.measurements.append(message)
        raise DeliveryError("simulated outage", retryable=True)

    def send_heartbeat(self, message):
        self.heartbeats.append(message)
        return {"id": len(self.heartbeats)}


class EmulatorTests(unittest.TestCase):
    def test_ds18b20_autodetection_and_fallback(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            sensor = AutoTemperatureSensor(5, devices_path=root, seed=7)
            self.assertTrue(Decimal("18") <= sensor.read() <= Decimal("30"))
            self.assertEqual(sensor.source, "EMULATOR")
            device = root / "28-0b257595b827"
            device.mkdir()
            reading = device / "w1_slave"
            reading.write_text("5d 01 4b 46 7f ff 0c 10 94 : crc=94 YES\n5d 01 4b 46 7f ff 0c 10 94 t=21812\n", encoding="ascii")
            self.assertEqual(sensor.read(), Decimal("21.812"))
            self.assertEqual(sensor.source, "SENSOR")
            reading.write_text("5d 01 4b 46 7f ff 0c 10 94 : crc=00 NO\n5d 01 4b 46 7f ff 0c 10 94 t=21812\n", encoding="ascii")
            self.assertTrue(Decimal("18") <= sensor.read() <= Decimal("30"))
            self.assertEqual(sensor.source, "EMULATOR")
            reading.write_text("60 01 4b 46 7f ff 0c 10 14 : crc=14 YES\n60 01 4b 46 7f ff 0c 10 14 t=22000\n", encoding="ascii")
            self.assertEqual(sensor.read(), Decimal("22.000"))
            self.assertEqual(sensor.source, "SENSOR")

    def test_zero_scratchpad_falls_back_but_real_zero_is_valid(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            device = root / "28-0b257595b827"
            device.mkdir()
            reading = device / "w1_slave"
            sensor = AutoTemperatureSensor(6, address=device.name, devices_path=root)
            reading.write_text(
                "00 00 00 00 00 00 00 00 00 : crc=00 YES\n"
                "00 00 00 00 00 00 00 00 00 t=0\n", encoding="ascii")
            self.assertTrue(Decimal("18") <= sensor.read() <= Decimal("30"))
            self.assertEqual(sensor.source, "EMULATOR")
            reading.write_text(
                "00 00 4b 46 7f ff 0c 10 c8 : crc=c8 YES\n"
                "00 00 4b 46 7f ff 0c 10 c8 t=0\n", encoding="ascii")
            self.assertEqual(sensor.read(), Decimal("0.000"))
            self.assertEqual(sensor.source, "SENSOR")
            reading.write_text("", encoding="ascii")
            self.assertTrue(Decimal("18") <= sensor.read() <= Decimal("30"))
            self.assertEqual(sensor.source, "EMULATOR")

    def test_mismatched_scratchpad_lines_fall_back(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            device = root / "28-0b257595b827"
            device.mkdir()
            (device / "w1_slave").write_text(
                "5d 01 4b 46 7f ff 0c 10 94 : crc=94 YES\n"
                "60 01 4b 46 7f ff 0c 10 14 t=22000\n", encoding="ascii")
            sensor = AutoTemperatureSensor(6, address=device.name, devices_path=root)
            self.assertTrue(Decimal("18") <= sensor.read() <= Decimal("30"))
            self.assertEqual(sensor.source, "EMULATOR")

    def test_false_yes_with_bad_crc_falls_back(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            device = root / "28-0b257595b827"
            device.mkdir()
            (device / "w1_slave").write_text(
                "5d 01 4b 46 7f ff 0c 10 95 : crc=95 YES\n"
                "5d 01 4b 46 7f ff 0c 10 95 t=21812\n", encoding="ascii")
            sensor = AutoTemperatureSensor(6, address=device.name, devices_path=root)
            self.assertTrue(Decimal("18") <= sensor.read() <= Decimal("30"))
            self.assertEqual(sensor.source, "EMULATOR")

    def test_explicit_addresses_keep_detector_identity_when_one_probe_disappears(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            first = root / "28-0b25758d081d"
            second = root / "28-0b257595b827"
            first.mkdir()
            second.mkdir()
            (first / "w1_slave").write_text("22 01 4b 46 7f ff 0c 10 db : crc=db YES\n22 01 4b 46 7f ff 0c 10 db t=18125\n", encoding="ascii")
            (second / "w1_slave").write_text("35 01 4b 46 7f ff 0c 10 5f : crc=5f YES\n35 01 4b 46 7f ff 0c 10 5f t=19312\n", encoding="ascii")
            original = AutoTemperatureSensor(6, address=second.name, devices_path=root)
            added = AutoTemperatureSensor(7, address=first.name, devices_path=root)
            self.assertEqual(original.read(), Decimal("19.312"))
            self.assertEqual(added.read(), Decimal("18.125"))
            (first / "w1_slave").unlink()
            self.assertEqual(original.read(), Decimal("19.312"))
            self.assertEqual(original.source, "SENSOR")
            self.assertTrue(Decimal("18") <= added.read() <= Decimal("30"))
            self.assertEqual(added.source, "EMULATOR")

    def test_reproducible_normal_spike_and_failure(self):
        first = DoseRateEmulator(4, seed=7, spike_every=3, failure_every=2)
        second = DoseRateEmulator(4, seed=7, spike_every=3, failure_every=2)
        self.assertEqual(first.read(), second.read())
        with self.assertRaises(SensorReadError):
            first.read()
        with self.assertRaises(SensorReadError):
            second.read()
        self.assertEqual(str(first.read()), "1.200")
        self.assertEqual(str(second.read()), "1.200")

    def test_warning_alarm_recovery_and_failure_order(self):
        sensor = DoseRateEmulator(4, seed=7, warning_every=2,
                                  spike_every=3, failure_every=5)
        self.assertLess(sensor.read(), Decimal("0.5"))
        self.assertEqual(sensor.read(), Decimal("0.600"))
        self.assertEqual(sensor.read(), Decimal("1.200"))
        self.assertEqual(sensor.read(), Decimal("0.600"))
        with self.assertRaises(SensorReadError):
            sensor.read()
        self.assertEqual(sensor.read(), Decimal("1.200"))
        self.assertLess(sensor.read(), Decimal("0.5"))

    def test_temperature_emulator_and_mixed_runner(self):
        sensor = TemperatureEmulator(5, seed=7, failure_every=2)
        self.assertTrue(Decimal("18") <= sensor.read() <= Decimal("30"))
        with self.assertRaises(SensorReadError):
            sensor.read()
        mixed = Config(**{**config().__dict__, "temperature_detector_ids": (5,)})
        clock = FakeClock()
        events = []
        SimulatorRunner(mixed, client=None, emit=events.append,
                        sensors=[DoseRateEmulator(4, seed=4), TemperatureEmulator(5, seed=5)],
                        clock=clock.monotonic, sleep=clock.sleep).run(samples=1)
        readings = [event["payload"] for event in events if event.get("kind") == "measurement"]
        self.assertEqual({row["unit"] for row in readings}, {"uSv/h", "°C"})
        self.assertEqual({row["detectorId"] for row in readings}, {4, 5})
        self.assertEqual({row["source"] for row in readings}, {"EMULATOR"})

    def test_heartbeat_continues_after_sensor_and_delivery_failures(self):
        clock = FakeClock()
        client = FakeClient()
        events = []
        SimulatorRunner(
            config(), client=client, emit=events.append,
            failure_every=2, clock=clock.monotonic, sleep=clock.sleep,
        ).run(samples=3)
        self.assertEqual(len(client.measurements), 2)
        self.assertEqual(len(client.heartbeats), 4)
        self.assertEqual([event["event"] for event in events].count("sensor_error"), 1)
        self.assertEqual([event["event"] for event in events].count("delivery_error"), 2)
        self.assertEqual([event["event"] for event in events].count("sent"), 4)
        self.assertEqual(clock.now, 10.0)

    def test_continuous_run_sends_heartbeats_until_interrupted(self):
        clock = FakeClock()
        events = []

        def stop_after_16_seconds(seconds):
            clock.sleep(seconds)
            if clock.now >= 16:
                raise KeyboardInterrupt

        runner = SimulatorRunner(config(), client=None, emit=events.append,
                                 clock=clock.monotonic, sleep=stop_after_16_seconds)
        with self.assertRaises(KeyboardInterrupt):
            runner.run(samples=None)
        self.assertEqual(sum(event.get("kind") == "measurement" for event in events), 4)
        self.assertEqual(sum(event.get("kind") == "heartbeat" for event in events), 6)

    def test_cli_dry_run_needs_no_token_and_does_not_send(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "config.toml"
            path.write_text(
                'server_url="http://127.0.0.1:8080"\n'
                'station_id=1\ndetector_ids=[4]\nunit="uSv/h"\n'
                'measurement_interval_seconds=5\nheartbeat_interval_seconds=30\n'
                'request_timeout_seconds=1\noutbox_path="data/outbox.sqlite3"\n',
                encoding="utf-8",
            )
            output = io.StringIO()
            with contextlib.redirect_stdout(output):
                result = main(["--config", str(path), "simulate", "--samples", "1", "--spike-every", "1"])
            self.assertEqual(result, 0)
            events = [json.loads(line) for line in output.getvalue().splitlines()]
            self.assertEqual([event["kind"] for event in events], ["heartbeat", "measurement"])
            self.assertEqual(events[1]["payload"]["value"], 1.2)
            self.assertEqual(events[1]["payload"]["detectorId"], 4)

    def test_cli_forever_stops_cleanly_on_ctrl_c(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "config.toml"
            path.write_text(
                'server_url="http://127.0.0.1:8080"\n'
                'station_id=1\ndetector_ids=[4]\nunit="uSv/h"\n'
                'measurement_interval_seconds=5\nheartbeat_interval_seconds=30\n'
                'request_timeout_seconds=1\noutbox_path="data/outbox.sqlite3"\n',
                encoding="utf-8",
            )
            with patch("radiation_pi.cli.SimulatorRunner.run", side_effect=KeyboardInterrupt) as run:
                with contextlib.redirect_stderr(io.StringIO()):
                    result = main(["--config", str(path), "simulate", "--forever"])
            self.assertEqual(result, 0)
            run.assert_called_once_with(samples=None)

    def test_custom_sensor_uses_same_runner_and_is_validated(self):
        class FixedSensor:
            detector_id = 4

            def read(self):
                return Decimal("0.125")

        clock = FakeClock()
        events = []
        SimulatorRunner(config(), client=None, emit=events.append,
                        sensors=[FixedSensor()], clock=clock.monotonic,
                        sleep=clock.sleep).run(samples=1)
        measurement = next(event for event in events if event.get("kind") == "measurement")
        self.assertEqual(str(measurement["payload"]["value"]), "0.125")
        with self.assertRaisesRegex(ValueError, "match configured"):
            SimulatorRunner(config(), client=None, emit=events.append,
                            sensors=[DoseRateEmulator(3)])


if __name__ == "__main__":
    unittest.main()
