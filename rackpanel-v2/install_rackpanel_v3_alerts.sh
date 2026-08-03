#!/usr/bin/env bash
set -euo pipefail

SOURCE_DIR="$(cd "$(dirname "$0")" && pwd)"
APP="/home/loki/loki-rackpanel_v2/rackpanel.py"
CONFIG="/opt/rackpanel/config.json"
STAMP="$(date +%Y%m%d-%H%M%S)"

sudo systemctl stop rackpanel.service || true
sudo cp -a "$APP" "${APP}.bak-v3-${STAMP}"
sudo cp -a "$CONFIG" "${CONFIG}.bak-v3-${STAMP}"

sudo install -m 0755 \
  "$SOURCE_DIR/rackpanel_v3_acknowledged_alerts.py" \
  "$APP"

# Preserve all existing settings but guarantee the four physical LED pairs.
sudo python3 - <<'PY'
import json
from pathlib import Path
path = Path('/opt/rackpanel/config.json')
config = json.loads(path.read_text())
config['led_pairs'] = {
    'power': [17, 27],
    'io': [22, 23],
    'link': [16, 20],
    'warn': [21, 26],
}
path.write_text(json.dumps(config, indent=2) + '\n')
PY

sudo python3 -m py_compile "$APP"
sudo python3 -m json.tool "$CONFIG" >/dev/null
sudo systemctl reset-failed rackpanel.service
sudo systemctl start rackpanel.service
sleep 3
sudo systemctl status rackpanel.service --no-pager -l

echo
echo "Hold the button for 3 seconds to acknowledge all visible alerts."
