#!/bin/sh
# Run once as root on the Pi: sudo sh scripts/install-reboot-helper.sh
set -eu

if [ "$(id -u)" -ne 0 ]; then
    echo 'Run this installer with sudo.' >&2
    exit 1
fi

helper=/usr/local/sbin/radiation-pi-reboot
rule=/etc/sudoers.d/radiation-pi-reboot
tmp_helper=$(mktemp)
tmp_rule=$(mktemp)
trap 'rm -f "$tmp_helper" "$tmp_rule"' EXIT HUP INT TERM

cat > "$tmp_helper" <<'EOF'
#!/bin/sh
set -eu
[ "$#" -eq 0 ] || exit 2
exec /usr/bin/systemctl reboot
EOF

printf '%s\n' 'radmon ALL=(root) NOPASSWD: /usr/local/sbin/radiation-pi-reboot ""' > "$tmp_rule"
visudo -cf "$tmp_rule" >/dev/null
install -o root -g root -m 0755 "$tmp_helper" "$helper"
install -o root -g root -m 0440 "$tmp_rule" "$rule"
visudo -cf "$rule" >/dev/null
echo 'Pi reboot button helper installed. No reboot was performed.'
