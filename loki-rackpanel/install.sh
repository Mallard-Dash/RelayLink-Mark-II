#!/usr/bin/env bash
set -euo pipefail

SOURCE_DIR="$(cd "$(dirname "$0")" && pwd)"

sudo apt update
sudo apt install -y python3-pil python3-psutil python3-gpiozero fonts-dejavu-core

sudo install -d -m 0755 /opt/rackpanel
sudo install -d -m 0755 /var/lib/rackpanel
sudo install -m 0755 "$SOURCE_DIR/rackpanel.py" /opt/rackpanel/rackpanel.py
sudo install -m 0644 "$SOURCE_DIR/config.json" /opt/rackpanel/config.json
sudo install -m 0644 "$SOURCE_DIR/rackpanel.service" /etc/systemd/system/rackpanel.service
sudo touch /var/log/rackpanel-terminal.log
sudo chmod 0644 /var/log/rackpanel-terminal.log

sudo systemctl daemon-reload
sudo systemctl enable --now rackpanel.service

echo
echo "Rackpanelen är installerad."
echo "Status: sudo systemctl status rackpanel --no-pager"
echo "Logg:   sudo journalctl -u rackpanel -f"
