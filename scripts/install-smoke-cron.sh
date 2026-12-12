#!/bin/sh
set -eu
entry='*/5 * * * * cd /home/radmon/radiation-pi && /usr/bin/flock -n data/smoke-poll.lock data/smartlife-venv/bin/python scripts/poll_smoke_detector.py >> data/smoke-poll.log 2>&1'
current="$(crontab -l 2>/dev/null || true)"
if printf '%s\n' "$current" | grep -F 'scripts/poll_smoke_detector.py' >/dev/null; then
    echo 'Smoke detector poll is already scheduled.'
else
    { printf '%s\n' "$current"; printf '%s\n' "$entry"; } | crontab -
    echo 'Smoke detector poll scheduled every five minutes.'
fi
