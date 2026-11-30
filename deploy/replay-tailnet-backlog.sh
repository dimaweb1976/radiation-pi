#!/bin/sh
set -eu
cd /home/radmon/radiation-pi
export RADIATION_PI_TOKEN="$(cat "$HOME/.config/radiation-pi/device-token")"
while :; do
    echo "Replay batch started $(date -Is)"
    set +e
    .venv/bin/python -m radiation_pi --config config.pi-tailnet-replay.toml outbox-flush --limit 500
    result=$?
    set -e
    case "$result" in
        0) echo "Replay complete $(date -Is)"; exit 0 ;;
        2) sleep 2 ;;
        3) echo "Replay stopped: blocked message"; exit 3 ;;
        *) echo "Replay retry after exit $result"; sleep 15 ;;
    esac
done
