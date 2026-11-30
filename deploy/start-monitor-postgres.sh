#!/bin/sh
set -eu
cd /home/radmon/radiation-pi
export SSL_CERT_FILE=/home/radmon/radiation-pi/server.crt
exec .venv/bin/python -m radiation_pi \
    --config config.pi-lan-postgres.toml monitor --port 8765
