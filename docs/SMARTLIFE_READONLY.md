# Smart Life socket: read-only Pi check

The BLOW 10 A socket has DHCP address `192.168.200.129` (MAC `A8:80:55:7F:63:6C`).
TinyTuya discovery identified device ID `bf4185c0089ee64dd9vlln`, product ID
`keyjup78v54myhan` and protocol version **3.3**. The Local Key was not exposed
by discovery. From Pi, ICMP and TCP/6668 were reachable. Reserve the address in MikroTik DHCP
before relying on it; the current lease is dynamic.

This diagnostic **never switches the relay**. Do not connect the 2 kW fan heater
to the socket or a power strip for automated control. Use a lamp for later
switching tests.

Run the network-only check (no Python packages or credentials needed):

```sh
cd ~/radiation-pi
python3 scripts/smartlife_status.py probe
```

To read the device's data points, obtain its Local Key
with the [TinyTuya setup wizard](https://github.com/jasonacox/tinytuya#setup-wizard---getting-local-keys).
The wizard requires a Tuya IoT developer project linked to the account used in
the Smart Life app. Keep the project's API credentials and the Local Key private.
Run the wizard from a private directory; its output contains secrets.

Install TinyTuya into a separate virtual environment:

```sh
cd ~/radiation-pi
python3 -m venv data/smartlife-venv
data/smartlife-venv/bin/python -m pip install tinytuya
```

Create `data/smartlife.local.json` using the Local Key returned for
this socket. `data/` is Git-ignored. Replace the placeholders locally and do
not send this file or its contents to chat:

```json
{
  "device_id": "bf4185c0089ee64dd9vlln",
  "local_key": "LOCAL_KEY_FROM_WIZARD",
  "address": "192.168.200.129",
  "version": 3.3
}
```

```sh
chmod 600 data/smartlife.local.json
data/smartlife-venv/bin/python scripts/smartlife_status.py status
```

The output contains the raw `dps` map. Identify the relay and any power
measurements from the actual response; their IDs can differ by model. The
diagnostic does not log the key and has no on/off operation.

## Smoke Detector on the Pi monitor

The paired Smoke Detector is read through Tuya Cloud because no local IP was
found for it. `scripts/poll_smoke_detector.py` uses the private
`data/smartlife-wizard/tinytuya.json` created by the wizard, stores only smoke
state, tamper alarm (`temper_alarm` in Tuya's API), battery percentage, online
flag and poll times in
`data/smoke-status.json`. It sends no device commands. The public Pi monitor
reads this cache; it never exposes API credentials or local keys. A failed poll
or a successful response older than ten minutes is marked unavailable.

The poll uses two cloud reads every five minutes. Install the cron schedule
once with `sh scripts/install-smoke-cron.sh`; run a manual check with
`data/smartlife-venv/bin/python scripts/poll_smoke_detector.py`.
The Tuya developer trial may expire or enforce rate limits. The physical smoke
detector and its audible alarm remain the primary warning mechanism; this web
display is informational.
