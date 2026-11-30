#!/bin/sh
set -eu
cd /home/radmon/radiation-pi
exec .venv/bin/python -m radiation_pi \
    --config config.pi-tailnet-postgres.toml monitor --port 8765
