#!/bin/sh
# Test-only token and H2 server. Do not use with the operational database.
set -eu
cd /home/radmon/radiation-pi
mkdir -p /home/radmon/radiation-pi/data/pi-lan
export SSL_CERT_FILE=/home/radmon/radiation-pi/server.crt
export RADIATION_PI_TOKEN=pi-integration-device-token-only
exec /usr/bin/flock -n /home/radmon/radiation-pi/data/pi-lan/emulator.lock \
    /home/radmon/radiation-pi/.venv/bin/python -m radiation_pi \
    --config /home/radmon/radiation-pi/config.pi-lan-continuous.toml \
    simulate --forever --seed 7 --send
