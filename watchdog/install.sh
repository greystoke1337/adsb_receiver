#!/bin/bash
# Install the zero-reception watchdog on the Pi. Run from this folder:
#   sudo ./install.sh
set -euo pipefail
cd "$(dirname "$0")"
install -m 755 adsb-watchdog.sh /usr/local/bin/adsb-watchdog.sh
install -m 644 adsb-watchdog.service adsb-watchdog.timer /etc/systemd/system/
mkdir -p /var/lib/adsb-watchdog
systemctl daemon-reload
systemctl enable --now adsb-watchdog.timer
systemctl list-timers adsb-watchdog.timer --no-pager
