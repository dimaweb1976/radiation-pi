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
the arithmetic mean of those two current readings. In automatic cycles after
the initial start, below 16 °C it turns the socket on, and at 18 °C or above
it turns it off. Between those values it
keeps the existing relay state. A missing, stale, emulated or invalid reading
disables tracking and requests OFF. After a monitor restart, tracking starts
disabled and must be enabled again manually. While disabled, Pi reads and
displays the actual socket state without changing it.
On explicitly enabling tracking, Pi starts heating immediately if the mean is
below the upper threshold, even when it is already above the lower threshold.
At or above the upper threshold it keeps the relay OFF. After heating reaches
the upper threshold, the next cycle starts only when the mean falls below the
lower threshold. A repeated enable request during an active cycle does not
restart that cycle. If the socket changes externally while tracking is active,
Pi stops tracking, records the observed ON/OFF state, and leaves it unchanged.
This covers both Smart Life and the socket button; Pi cannot distinguish those
two sources from the relay status alone. Manual ON has no Pi temperature cutoff
and may have no socket countdown. The control page labels this explicitly.

The authenticated control page also lets you set both thresholds in 0.1 °C
steps. Each must be from 5 to 30 °C and the OFF threshold must be at least
1 °C above the ON threshold. The settings are saved privately in
`data/thermostat-settings.json` and restored after a reboot. If tracking is
currently enabled, saving new thresholds reevaluates the relay immediately.
The current confirmed relay state is the hysteresis memory while tracking is
enabled: after switching ON below the lower threshold, it stays ON until the
upper threshold, even if the lower threshold is changed in between. Repeating
the enable request does not clear that state. Explicitly disabling an active
Pi-controlled cycle sends OFF. An external socket switch releases control and
preserves the manual state. A sensor failure stops a Pi-controlled cycle and
requests OFF; it does not switch off a socket already in manual mode.

The socket clears its countdown when switched on, so the controller arms and
verifies DPS 9 immediately after switching on. It refreshes a 120-second countdown
while tracking. If the Pi process or
network fails, the socket turns itself off after that countdown. Heating continues
while both sensors are fresh and the mean stays below the OFF threshold; there is
no separate continuous-runtime limit.
The button to disable an active Pi-controlled cycle sends OFF immediately. In
manual mode Pi only observes the relay. To return to automatic control, use
"Передать управление Pi" after the physical sensors are working again.

Verify the actual socket rating, wiring, heater condition, and safe clearance
before use. The 120-second countdown protects against loss of Pi control, but
does not limit the total heating time while the controller runs normally.
