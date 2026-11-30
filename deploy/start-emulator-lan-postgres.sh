#!/bin/sh
set -eu
cd /home/radmon/radiation-pi
mkdir -p data/pi-postgres
export SSL_CERT_FILE=/home/radmon/radiation-pi/server.crt
export RADIATION_PI_TOKEN="$(cat "$HOME/.config/radiation-pi/device-token")"
exec /usr/bin/flock -n data/pi-postgres/emulator.lock \
    .venv/bin/python -m radiation_pi \
    --config config.pi-lan-postgres.toml \
    simulate --forever --seed 7 --send
