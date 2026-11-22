#!/bin/sh
set -eu
project=/home/radmon/radiation-pi
entry="@reboot $project/deploy/start-emulator-lan-test.sh >> $project/data/pi-lan/emulator.log 2>&1"
mkdir -p "$project/data/pi-lan"
chmod 700 "$project/deploy/start-emulator-lan-test.sh"
if ! (crontab -l 2>/dev/null || true) | grep -Fqx "$entry"; then
    { crontab -l 2>/dev/null || true; printf '%s\n' "$entry"; } | crontab -
fi
if pgrep -f '[p]ython.*radiation_pi.*simulate --forever' >/dev/null; then
    printf 'Emulator is already running; autostart is scheduled.\n'
else
    nohup "$project/deploy/start-emulator-lan-test.sh" >> "$project/data/pi-lan/emulator.log" 2>&1 < /dev/null &
    sleep 2
    if ! pgrep -f '[p]ython.*radiation_pi.*simulate --forever' >/dev/null; then
        printf 'Emulator did not start; inspect data/pi-lan/emulator.log.\n' >&2
        exit 1
    fi
    printf 'Emulator started and autostart is scheduled.\n'
fi
