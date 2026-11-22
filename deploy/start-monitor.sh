#!/bin/sh
set -eu
cd /home/radmon/radiation-pi
export SSL_CERT_FILE=/home/radmon/radiation-pi/server.crt
exec /home/radmon/radiation-pi/.venv/bin/python -m radiation_pi \
    --config /home/radmon/radiation-pi/config.pi-lan.example.toml monitor --port 8765
