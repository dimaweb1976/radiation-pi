# Direct Pi → Windows HTTPS and public Pi monitor

This is an isolated test setup. The Windows server uses a file-backed H2 test database and test-only tokens on `192.168.200.105:18443`. The Pi sends directly over TLS; no SSH tunnel is used. The Pi web monitor is read-only, listens only on `127.0.0.1:8765`, and can be published on a public `*.ts.net` HTTPS address with Tailscale Funnel. It never serves the device token or outbox.

## Windows: start and seed the HTTPS test server

Find the Windows LAN IPv4 address with `ipconfig`. If it is not `192.168.200.105`, pass the actual address to both scripts and update `config.pi-lan.example.toml`. From PowerShell:

```powershell
cd D:\RadiationMonitor\radiation-pi
.\scripts\start-test-server-lan-https.ps1 -LanAddress 192.168.200.105
```

Keep this terminal open. The script creates `data/lan-https/server.crt` and `server.p12` once, then starts Spring Boot on HTTPS port 18443. The H2 database is stored in `data/lan-https/radiation-test.mv.db`, so stations and measurements survive a server restart. The certificate has the LAN IP in its subject alternative name. If the IP changes, create a new certificate and install it on Pi. Database, certificate and private key files are ignored by Git.

To open `https://192.168.200.105:18443/` in a Windows browser without a certificate warning, trust the certificate generated on this computer for the current Windows user:

```powershell
Import-Certificate -FilePath .\data\lan-https\server.crt -CertStoreLocation Cert:\CurrentUser\Root
```

Verify the certificate fingerprint before importing it if it was copied from another machine. This trust entry applies only to the current Windows user. The Pi separately verifies its copy of the same certificate.

In another PowerShell terminal, seed the fresh H2 database through verified HTTPS:

```powershell
cd D:\RadiationMonitor\radiation-pi
python .\scripts\seed-test-server-lan-https.py --address 192.168.200.105 --certificate .\data\lan-https\server.crt
```

Run as Administrator to allow only the Pi to reach the test port through Windows Firewall:

```powershell
New-NetFirewallRule -DisplayName 'Radiation Pi HTTPS test' -Direction Inbound -Action Allow -Protocol TCP -LocalPort 18443 -LocalAddress 192.168.200.105 -RemoteAddress 192.168.200.108 -Profile Private
```

Do not forward port 18443 on the router. Seed the database only when it is empty. The test database is separate from operational PostgreSQL.

## Transfer the client and trust the server certificate on Pi

For passwordless Windows → Pi SSH, run `scripts/install-pi-ssh-key.ps1` once in your own PowerShell terminal. It asks for the `radmon` password once, installs only the public Ed25519 key, verifies a batch-mode login, then writes an SSH host entry for `radiation-pi` and `192.168.200.108`. The private key stays in the Windows user's `.ssh` directory and is never copied to Pi or the repository. Subsequent `ssh` and `scp` commands use the key without a password prompt. The Codex sandbox may still require a separate network execution approval.

From Windows PowerShell:

```powershell
cd D:\RadiationMonitor\radiation-pi
scp -r .\src\radiation_pi radmon@192.168.200.108:~/radiation-pi/src/
scp .\config.pi-lan.example.toml .\data\lan-https\server.crt radmon@192.168.200.108:~/radiation-pi/
scp .\deploy\radiation-pi-monitor.service radmon@192.168.200.108:~/radiation-pi/
ssh radmon@192.168.200.108
```

On Pi:

```sh
cd ~/radiation-pi
sudo install -m 0644 server.crt /usr/local/share/ca-certificates/radiation-test.crt
sudo update-ca-certificates
curl --fail https://192.168.200.105:18443/api/stations
.venv/bin/python -m pip install -e .
export RADIATION_PI_TOKEN='pi-integration-device-token-only'
.venv/bin/python -m radiation_pi --config config.pi-lan.example.toml check-config
.venv/bin/python -m radiation_pi --config config.pi-lan.example.toml simulate --forever --seed 7 --send
```

Use Ctrl+C to stop the emulator. For a continuously online station, keep this process running. The old tunnel-based outbox is tied to its old URL; this LAN configuration uses a separate `data/pi-lan/outbox.sqlite3`. Before switching from a real outbox, check and flush any pending messages against its original URL.

For this isolated test only, `deploy/start-emulator-lan-test.sh` sets the fixed H2 test token and certificate path. `config.pi-lan-continuous.toml` sends measurements every 30 seconds and heartbeats every 15 seconds. The script uses `flock` to prevent a duplicate emulator. To start it now and after Pi reboot without sudo, run `sh scripts/install-emulator-autostart.sh`. If the Windows server is down, the Pi queues observations and retries when the server returns; inspect `outbox-status` if it is offline for a long time. This is still simulated test data, not physical sensor readings.

When a DS18B20 is connected to GPIO4, run `sudo sh scripts/enable-onewire.sh` once on Pi. The client then reads the physical probe automatically on every temperature cycle and labels it `SENSOR`. If the probe disappears or its CRC fails, it uses a labeled `EMULATOR` reading. The dose-rate detector remains emulated. The source is stored with each measurement, so both dashboards distinguish real and simulated values even after reconnect or outbox replay.

If the server was previously started with an in-memory H2 database and the Pi outbox contains messages blocked with HTTP 404 after a reset, stop the emulator, seed the empty file-backed H2 database, then run `python3 scripts/recover-test-outbox-after-h2-reset.py` on Pi. The script backs up SQLite and changes only 404-blocked test messages back to pending. Flush with `SSL_CERT_FILE=$PWD/server.crt RADIATION_PI_TOKEN=pi-integration-device-token-only .venv/bin/python -m radiation_pi --config config.pi-lan.example.toml outbox-flush --limit 1200`, then restart the emulator.

## Public HTTPS monitor from Pi

The monitor reads only the chosen station's public read API. It shows status, latest heartbeat metrics, and latest measurements. It does not accept writes. First test it locally on Pi in a separate SSH terminal:

The API keeps timestamps in UTC. The Spring Boot dashboard and Pi monitor display them in `Europe/Riga` time, including daylight-saving changes.

```sh
cd ~/radiation-pi
.venv/bin/python -m radiation_pi --config config.pi-lan.example.toml monitor --port 8765
```

Open `http://127.0.0.1:8765/` from Pi, or use `curl` there. For continuous operation, stop the foreground monitor and install its service:

For the current `radmon` installation, the supplied cron installer starts the monitor now and at boot without sudo. It sets `SSL_CERT_FILE` to the copied test certificate:

```sh
cd ~/radiation-pi
sh scripts/install-monitor-cron.sh
```

Alternatively, an administrator can install the supplied systemd service:

```sh
sudo install -m 0644 ~/radiation-pi/radiation-pi-monitor.service /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable --now radiation-pi-monitor.service
systemctl status radiation-pi-monitor.service
```

Install Tailscale on Pi following its official Linux instructions, then authenticate the Pi with `sudo tailscale up`. Enable Funnel for the tailnet when prompted. Publish only the loopback monitor:

```sh
sudo tailscale set --operator=radmon
tailscale funnel --bg 8765
tailscale funnel status
```

Funnel prints a public `https://<pi-name>.<tailnet>.ts.net/` address with a valid HTTPS certificate. It works through NAT without a router port forward. Anyone with the URL can read these station values, so use only data intended for public viewing. Funnel exposes the monitor on Pi, not the Spring Boot admin API or the Pi's SSH service. To stop publication, run `tailscale funnel --https=443 off`.

When the Windows server is unavailable, the Pi monitor remains available and switches to a clearly marked local view. The client keeps recent measurements in its SQLite outbox database even after successful delivery, so the monitor can show fresh local readings and physical-sensor averages for the last hour. The page also shows the number of messages awaiting delivery. It returns to the server view automatically when the server responds again. The H2 data survives a restart, but the Windows process still needs to be started again. For a permanent deployment, point the Pi config to a stable HTTPS server and use a separate station token and persistent database.

## Operational PostgreSQL server

The sibling Java project also has `run-lan-https.ps1` for its normal PostgreSQL database. Its `.env.local.ps1` supplies the database password and operational admin/device tokens. After testing the H2 setup, stop the test server or choose a different port, and run from Windows PowerShell:

```powershell
cd D:\RadiationMonitor\radiation-monitoring-system
.\run-lan-https.ps1 -LanAddress 192.168.200.105 -Port 8443 -KeyStorePath ..\radiation-pi\data\lan-https\server.p12 -KeyStorePasswordFile ..\radiation-pi\data\lan-https\keystore-password.txt
```

Add a Windows Firewall rule for TCP 8443 limited to the Pi's IP, as shown above for the test port. Create a separate Pi TOML config with `server_url = "https://192.168.200.105:8443"`, the operational station/detector IDs, and a new outbox path. Set `RADIATION_PI_TOKEN` to **that station's** operational device token; never reuse the H2 test token. The certificate already installed on Pi verifies this IP and can be used on either port. Do not run the simulator against real detectors or a production station unless you intentionally want simulated observations in the production database.
