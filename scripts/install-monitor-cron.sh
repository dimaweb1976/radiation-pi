#!/bin/sh
set -eu
project=/home/radmon/radiation-pi
entry="@reboot $project/deploy/start-monitor.sh >> $project/data/pi-lan/monitor.log 2>&1"
mkdir -p "$project/data/pi-lan"
chmod 700 "$project/deploy/start-monitor.sh"
if ! (crontab -l 2>/dev/null || true) | grep -Fqx "$entry"; then
    { crontab -l 2>/dev/null || true; printf '%s\n' "$entry"; } | crontab -
fi
status=$(curl -sS --max-time 2 -o /dev/null -w '%{http_code}' http://127.0.0.1:8765/ 2>/dev/null || true)
if [ "$status" = 000 ]; then
    nohup "$project/deploy/start-monitor.sh" >> "$project/data/pi-lan/monitor.log" 2>&1 < /dev/null &
fi
sleep 1
status=$(curl -sS --max-time 5 -o /dev/null -w '%{http_code}' http://127.0.0.1:8765/)
if [ "$status" != 200 ] && [ "$status" != 503 ]; then
    printf 'Monitor returned HTTP %s.\n' "$status" >&2
    exit 1
fi
printf 'Monitor is running at http://127.0.0.1:8765/ and is scheduled at boot.\n'
