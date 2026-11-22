#!/bin/sh
# Run once on the Pi: sudo sh scripts/enable-onewire.sh
set -eu
config=/boot/firmware/config.txt
if grep -Eq '^[[:space:]]*dtoverlay=w1-gpio([,[:space:]]|$)' "$config"; then
    if ! grep -Eq '^[[:space:]]*dtoverlay=w1-gpio,gpiopin=4([[:space:]]|$)' "$config"; then
        echo 'A different w1-gpio overlay is already configured; inspect config.txt before changing it.' >&2
        exit 1
    fi
else
    printf '\n[all]\ndtoverlay=w1-gpio,gpiopin=4\n' >> "$config"
fi
if ! dtoverlay -l | grep -q 'w1-gpio'; then
    dtoverlay w1-gpio gpiopin=4
fi
echo '1-Wire on GPIO4 is enabled now and configured for future boots.'
