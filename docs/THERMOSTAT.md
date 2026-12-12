# Pi temperature tracking with a Smart Life socket

The monitor's public page links to **Управление слежением**. That page requires
HTTP Basic authentication (`admin` plus the private password in
`data/thermostat.auth`). The password must stay only on the Pi. Generate it once:

```sh
cd ~/radiation-pi
umask 077
python3 -c 'import secrets; from pathlib import Path; Path("data/thermostat.auth").write_text(secrets.token_urlsafe(24))'
chmod 600 data/thermostat.auth
```

Read it in your own SSH terminal with `cat ~/radiation-pi/data/thermostat.auth`.
Never paste it into chat or commit it. The public monitoring page remains
read-only. POST actions require Basic authentication, a same-origin browser
request, and a CSRF token.

Enabling tracking requires two latest local **SENSOR** readings from the
configured DS18B20 detector IDs, each no older than 90 seconds. Pi calculates
the arithmetic mean of those two current readings. By default, below 16 °C it
turns the socket on, and at 18 °C or above it turns it off. Between those values it
keeps the existing relay state. A missing, stale, emulated or invalid reading
disables tracking and requests OFF. After a monitor restart, tracking starts
disabled and must be enabled again manually.
On enabling tracking while the mean is between thresholds, Pi starts with the
relay OFF. If the socket is switched externally while tracking is active, Pi
stops tracking and requests OFF rather than adopting that external state.

The authenticated control page also lets you set both thresholds in 0.1 °C
steps. Each must be from 5 to 30 °C and the OFF threshold must be at least
1 °C above the ON threshold. The settings are saved privately in
`data/thermostat-settings.json` and restored after a reboot. If tracking is
currently enabled, saving new thresholds reevaluates the relay immediately.

The socket clears its countdown when switched on, so the controller arms and
verifies DPS 9 immediately after switching on. It refreshes a 120-second countdown
while tracking. If the Pi process or
network fails, the socket turns itself off after that countdown. A 30-minute
continuous heating limit also disables tracking; manual re-enabling is needed.
The button to disable tracking sends OFF immediately.

Test with a small lamp. Do not use the 2 kW heater with the BLOW 10 A socket or
a power strip for unattended heating. Device ratings, condition, and safe
clearance must be assessed separately before any heater is connected.
