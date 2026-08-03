#!/usr/bin/env bash
set -euo pipefail

sudo systemctl stop rackpanel.service || true
STAMP="$(date +%Y%m%d-%H%M%S)"
sudo cp -a /opt/rackpanel/rackpanel.py "/opt/rackpanel/rackpanel.py.bak-$STAMP"
sudo cp -a /etc/systemd/system/rackpanel.service "/etc/systemd/system/rackpanel.service.bak-$STAMP"
sudo install -m 0755 rackpanel_v2.py /opt/rackpanel/rackpanel.py
sudo install -m 0644 rackpanel_v2.service /etc/systemd/system/rackpanel.service
sudo python3 -m py_compile /opt/rackpanel/rackpanel.py
sudo python3 -m json.tool /opt/rackpanel/config.json >/dev/null
sudo systemctl daemon-reload
sudo systemctl reset-failed rackpanel.service
sudo systemctl enable --now rackpanel.service
sleep 3
sudo systemctl status rackpanel.service --no-pager -l
