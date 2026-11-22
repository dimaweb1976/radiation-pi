# Run the Python emulators on Raspberry Pi against the Windows test server

This uses the existing Pi at `192.168.200.108` and the isolated Spring Boot H2 server on Windows. The server stays bound to `127.0.0.1:18081`; an SSH reverse tunnel exposes it only as `127.0.0.1:18081` on the Pi. The Python client therefore needs no LAN HTTP exception or production credentials. Keep the server, tunnel and Pi SSH terminals open during the test.

## Windows terminal 1: start the isolated server

```powershell
cd D:\RadiationMonitor\radiation-pi
.\scripts\start-test-server.ps1
```

Wait for `Tomcat started on port 18081`. The server uses an in-memory H2 database and the fixed test-only tokens in the script. Do not start the Java `demo` profile for this run.

## Windows terminal 2: seed a fresh test database and copy the updated client

```powershell
cd D:\RadiationMonitor\radiation-pi
.\scripts\seed-test-server.ps1
scp -r .\src\radiation_pi radmon@192.168.200.108:~/radiation-pi/src/
scp .\config.pi-tunnel.example.toml radmon@192.168.200.108:~/radiation-pi/
```

Enter the `radmon` SSH password in your own terminal when prompted. The seeding script must run once per fresh test server. It creates station 1, dose-rate detector 1 and temperature detector 2. The copy commands do not use GitHub and do not copy server secrets to the Pi.

## Windows terminal 3: keep the SSH tunnel open

```powershell
ssh -N -o ExitOnForwardFailure=yes -o ServerAliveInterval=30 -R 127.0.0.1:18081:127.0.0.1:18081 radmon@192.168.200.108
```

After entering the SSH password this terminal remains blank while the tunnel is active. If it exits or reports that forwarding failed, the emulator cannot send. The remote listener is limited to Pi loopback.

## Windows terminal 4: open a shell on Raspberry Pi

```powershell
ssh radmon@192.168.200.108
```

Then run these commands at the `radmon@radiation-pi` prompt:

```sh
cd ~/radiation-pi
.venv/bin/python -m pip install -e .
curl --fail http://127.0.0.1:18081/api/stations
export RADIATION_PI_TOKEN='pi-integration-device-token-only'
.venv/bin/python -m radiation_pi --config config.pi-tunnel.example.toml check-config
.venv/bin/python -m radiation_pi --config config.pi-tunnel.example.toml simulate --samples 10 --seed 7 --warning-every 2 --spike-every 3 --failure-every 5 --send
.venv/bin/python -m radiation_pi --config config.pi-tunnel.example.toml outbox-status
```

A successful run sends eight dose-rate readings, eight temperature readings and at least three heartbeats; the two simulated failures per detector are expected. `outbox-status` should print `[]`. Open <http://127.0.0.1:18081/> on Windows to see the dashboard. You can repeat only the `simulate` and `outbox-status` commands without reseeding.

The ten-sample command ends after roughly 20 seconds. To keep the station online on the dashboard, run the emulator continuously in the Pi terminal:

```sh
.venv/bin/python -m radiation_pi --config config.pi-tunnel.example.toml simulate --forever --seed 7 --warning-every 2 --spike-every 3 --failure-every 5 --send
```

Stop with Ctrl+C. The server marks the station `WARNING` after 60 seconds without a heartbeat and `OFFLINE` after 300 seconds; historical measurements remain visible. Keep the Windows server and SSH tunnel terminals open while testing.

If a send fails, inspect `outbox-status` before retrying. The queue is stored on the Pi at `~/radiation-pi/data/pi-tunnel/outbox.sqlite3`; the token is not stored in it. When finished, stop the tunnel and server with Ctrl+C in their Windows terminals. The H2 data disappears after server shutdown.
