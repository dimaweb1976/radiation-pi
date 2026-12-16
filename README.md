# radiation-pi

Python client for one radiation monitoring station. It supports dose-rate and DS18B20 temperature emulation, a replaceable `Sensor` interface, an isolated server integration suite, and installation instructions for Raspberry Pi. On Raspberry Pi it reads physical DS18B20 sensors over the configured 1-Wire GPIO when the bus is enabled.

## Identity

One process represents one station. Its station ID, permitted detector IDs and bearer token are configured locally. The server derives station identity from the token; `stationId` is never sent in measurement or heartbeat JSON.

Initial local mappings in the current server database:

| Station | Station ID | Dose-rate detector IDs |
| --- | ---: | --- |
| Riga-Lab-01 | 1 | 4 (DoseRate-01) |
| Liepaja-Post-01 | 2 | 3 (Gamma-01) |
| Radiation Pi | 3 | 5 (Pi Dose Rate); temperature: 6 and 7 (DS18B20) |

AirTrack-01 (ID 1) and WaterTrack-01 (ID 2) are excluded until their physical quantities, units and thresholds are defined. Temperature detectors must be created on the server with `type = "Temperature"`; their measurements use `°C`. The existing dose-rate detectors continue using `uSv/h`.

## Requirements and setup

- Python 3.11 or newer. The client has no third-party runtime dependencies.
- Use an isolated test server and test database for development. Its station and detector IDs must match the local configuration.

From the project directory in PowerShell:

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -e .
Copy-Item config.example.toml config.local.toml
$env:RADIATION_PI_TOKEN = '<test-device-token-for-this-station>'
.\.venv\Scripts\radiation-pi.exe --config config.local.toml check-config
```

The token comes from the test server's `RADIATION_DEVICE_TOKENS` entry for this station. Do not copy the server's `.env.local.ps1`: it contains administrator, database and other stations' credentials. `config.local.toml` is ignored by Git. An actual Pi must use an HTTPS server URL; plain HTTP is accepted only on loopback for local development.

To use a DS18B20 alongside a dose-rate detector, add `temperature_detector_ids = [<server detector ID>]` to the local TOML configuration. These IDs must be distinct from `detector_ids`. For a temperature-only station, set `detector_ids = []`. On Pi, `simulate` checks the 1-Wire bus on every temperature reading: a valid DS18B20 is marked `SENSOR`; if it is absent or has an invalid reading, the 18–30 °C fallback is marked `EMULATOR`. Dose-rate readings remain emulated. The Spring Boot dashboard and Pi monitor show the source for every new measurement; older records without a source say "Не указан". For more than one temperature detector, set temperature_sensor_addresses in the same order as temperature_detector_ids to bind each detector to a physical 1-Wire address. A missing or invalid probe then falls back to EMULATOR for its own detector ID without swapping the other probe. Without explicit addresses, devices use sorted 1-Wire address order.

On Pi, enable GPIO4 1-Wire now and after reboot with `sudo sh scripts/enable-onewire.sh`. The script checks for an existing overlay and avoids a duplicate config line. Check `ls /sys/bus/w1/devices/28-*` and `cat /sys/bus/w1/devices/28-*/w1_slave` before starting the client. `YES` and `t=21812` mean a valid 21.812 °C reading.

For direct Raspberry Pi → Windows HTTPS testing and the public read-only Pi web monitor, follow [the LAN HTTPS and public monitor guide](docs/LAN_HTTPS_PUBLIC_MONITOR.md). The monitor listens only on Pi loopback; Tailscale Funnel supplies a public HTTPS address without exposing the Spring Boot port on the router.

If the central server is unavailable, the Pi monitor switches to a clearly marked local view. It reads a rolling two-hour history kept in the same SQLite file as the delivery outbox, shows recent Pi measurements and their SENSOR/EMULATOR source, and displays the unsent queue count. The one-hour temperature averages use physical SENSOR readings only. The client continues queuing messages for replay when the server returns.

## Current Raspberry Pi deployment

Pi sends to the Windows PostgreSQL server through private Tailscale Serve at
https://dimlb.tail687131.ts.net. The server stores data in PostgreSQL at
127.0.0.1:5433/radiation. The Pi uses config.pi-tailnet-postgres.toml:
station 3, dose detector 5 and address-bound temperature detectors 6 and 7.
The script deploy/start-emulator-tailnet-postgres.sh reads only this station's
token from ~/.config/radiation-pi/device-token (mode 600). Cron starts it and
deploy/start-monitor-tailnet-postgres.sh at boot. Tailscale Funnel exposes only
the read-only Pi monitor at https://radiation-pi.tail687131.ts.net.

Current messages use data/pi-tailnet/outbox.sqlite3. The former LAN outbox
data/pi-postgres/outbox.sqlite3 is kept for historical replay after the network
change. Its backup is data/pi-postgres/outbox-before-url-change-20261129.sqlite3.
The older H2 test configuration remains separate.

## Thermostat diagnostics on Pi

When temperature tracking is enabled, every 20-second check appends a JSON line
to `data/thermostat-log/YYYY-MM-DD.jsonl` (UTC date). Each line contains the UTC
time, both detector IDs and latest values/sources/ages, rounded mean used by
the controller, thresholds, previous and observed relay states, desired state,
command, confirmed state, reason, error, socket countdown, and raw Tuya meter
DPS 17–20 before and after the command. The DPS values are deliberately kept
in device units; their scaling has not been verified for this socket. Changes
to thresholds, manual changes of the socket, and control errors are also logged.
Only the last 14 days of daily files are retained. The directory is private
to the `radmon` account and is ignored by Git; no Tuya keys or passwords are
written. Logging failure is shown on the monitor page but does not interrupt
relay safety checks. Read recent records with:

```bash
tail -n 20 ~/radiation-pi/data/thermostat-log/$(date -u +%F).jsonl
```

## Manual sends

These commands write data to the configured server, so check the URL and token first:

```powershell
.\.venv\Scripts\radiation-pi.exe --config config.local.toml send-measurement --detector-id 4 --value 0.546
.\.venv\Scripts\radiation-pi.exe --config config.local.toml send-measurement --detector-id 5 --value 22.375 --unit '°C'
.\.venv\Scripts\radiation-pi.exe --config config.local.toml send-heartbeat --cpu-temp 42.0 --free-disk-gb 16 --memory-percent 38
```

The measurement timestamp and message ID are generated when the command runs. The CLI stores each message in the SQLite outbox before its first HTTP attempt. A successful HTTP 200 removes it from the outbox. A queued retry exits with code 2, a blocked message with code 3, and invalid configuration or input with code 1. The server's `messageId` deduplication makes replay safe when a response is lost after the server committed the message.

If a manual send is queued, use `outbox-flush` to retry it. Running the original `send-measurement` or `send-heartbeat` command again creates a new observation with a new message ID.

## Local emulator

The emulator reads each configured dose-rate and temperature detector every `measurement_interval_seconds` and sends an independent simulated station heartbeat every `heartbeat_interval_seconds`. Its default is a local dry run: it prints JSON events, needs no token, and makes no HTTP requests.

```powershell
.\.venv\Scripts\radiation-pi.exe --config config.example.toml simulate --samples 10 --seed 7
.\.venv\Scripts\radiation-pi.exe --config config.example.toml simulate --samples 10 --seed 7 --warning-every 2 --spike-every 3 --failure-every 5
```

Normal readings vary from 0.080 to 0.180 `uSv/h`. `--warning-every N` produces `0.600 uSv/h`, `--spike-every N` produces `1.200 uSv/h`, and `--failure-every N` simulates a missing sensor reading. On a collision the priority is failure, alarm, then warning. The seed makes values repeatable; message IDs and timestamps remain unique. A failed sensor read does not stop heartbeats. The emulator does not cover air or water detectors.

To write to an **isolated test server**, configure its URL, detector IDs and device token, then add `--send`:

```powershell
$env:RADIATION_PI_TOKEN = '<test-device-token-for-this-station>'
.\.venv\Scripts\radiation-pi.exe --config config.local.toml simulate --samples 10 --seed 7 --send
```

For a station that should remain online during a test, run `simulate --forever --send` and stop it with Ctrl+C. Keep the server and network tunnel running too. A finite `--samples` run stops sending heartbeats when it ends; the server then marks the station `WARNING` after 60 seconds and `OFFLINE` after 300 seconds, while retaining its readings.

Each attempted send is reported. With `--send`, generated messages use the same outbox as manual sends. A dry run does not create or use an outbox. Use only an isolated test server for emulator writes.

## Outbox and recovery

The default outbox path is `data/outbox.sqlite3` relative to the configuration file. The file is bound to the configured station ID and server URL; a different station or server needs its own outbox path. It contains measurements and health metrics, but no bearer token. Keep it on persistent local storage and include it in device backups. `data/` is ignored by Git.

Pending messages are sent oldest first. Network errors, HTTP 429 and HTTP 5xx keep the same bytes and schedule another attempt after 1, 2, 4, 8, ... seconds, capped at 5 minutes. HTTP 400, 403, 404 and 409 move the message to `blocked` for operator review. A blocked message is retained and is never retried automatically. Later pending messages can proceed on a later flush.

```powershell
.\.venv\Scripts\radiation-pi.exe --config config.local.toml outbox-status
.\.venv\Scripts\radiation-pi.exe --config config.local.toml outbox-flush
```

`outbox-status` lists message IDs, attempts, states and HTTP status without a token. `outbox-flush` needs the device token and sends due messages. While the emulator runs with `--send`, each new event also triggers a flush. When it is stopped, run `outbox-flush` after the retry time or restart the emulator. There is no background daemon yet.

`outbox-flush` and `simulate --send` return code 2 while pending messages remain and code 3 if a blocked message remains. Inspect `outbox-status` before retrying blocked records.

After fixing the cause of a blocked message, explicitly release it and flush:

```powershell
.\.venv\Scripts\radiation-pi.exe --config config.local.toml outbox-retry --message-id <message-id>
.\.venv\Scripts\radiation-pi.exe --config config.local.toml outbox-flush
```

Do not delete the outbox to clear errors: that would discard unsent observations.

## Tests

```powershell
$env:PYTHONPATH = 'src'
python -m unittest discover -s tests -v
```

The tests use a local HTTP server or fake clock and never write to PostgreSQL. See [the API contract](docs/API_CONTRACT.md) for request bodies and response handling.

The opt-in [server integration suite](docs/INTEGRATION_TEST.md) starts Spring Boot against an isolated H2 database and checks the full HTTP path. [Pi installation instructions](docs/PI_INSTALL.md) and systemd outbox timer files are prepared for when a device is available. The sensor adapter contract is in `src/radiation_pi/sensor.py`.

For a manual end-to-end run of the server and Python emulators, follow [the local test-run sequence](docs/TEST_RUN.md). It creates disposable station and detector fixtures in H2 and checks measurements, heartbeats and threshold events.

To run the same emulators **on the Raspberry Pi** while keeping the test server on Windows loopback, follow [the Pi emulator test sequence](docs/PI_EMULATOR_TEST.md). It uses an SSH reverse tunnel and the separate `config.pi-tunnel.example.toml` configuration.
