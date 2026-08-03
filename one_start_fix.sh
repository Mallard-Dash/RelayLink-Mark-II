#!/usr/bin/env bash
set -Eeuo pipefail

SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
APP_SOURCE="$SCRIPT_DIR/rackpanel_v3_acknowledged_alerts.py"
API_SOURCE="$SCRIPT_DIR/relaylink_api.py"
DEFAULT_CONFIG="$SCRIPT_DIR/loki-rackpanel/config.json"
LOGO_SOURCE="$SCRIPT_DIR/loki-rackpanel/BootLogo.png"
SERVICE_SOURCE="$SCRIPT_DIR/loki-rackpanel/rackpanel.service"

INSTALL_DIR="/opt/rackpanel"
APP="$INSTALL_DIR/rackpanel.py"
API_MODULE="$INSTALL_DIR/relaylink_api.py"
CONFIG="$INSTALL_DIR/config.json"
LOGO="$INSTALL_DIR/BootLogo.png"
SERVICE="/etc/systemd/system/rackpanel.service"
STATE_DIR="/var/lib/rackpanel"
TERMINAL_LOG="/var/log/rackpanel-terminal.log"

if [[ "$#" -ne 0 ]]; then
  echo "Usage: $0" >&2
  exit 2
fi

for required in "$APP_SOURCE" "$API_SOURCE" "$DEFAULT_CONFIG" "$LOGO_SOURCE" "$SERVICE_SOURCE"; do
  if [[ ! -f "$required" ]]; then
    echo "Missing required project file: $required" >&2
    exit 1
  fi
done

if [[ "$EUID" -eq 0 ]]; then
  SUDO=""
elif command -v sudo >/dev/null 2>&1; then
  SUDO="sudo"
else
  echo "Run as root or install sudo." >&2
  exit 1
fi

run_root() {
  if [[ -n "$SUDO" ]]; then
    sudo "$@"
  else
    "$@"
  fi
}

BACKUP_DIR=""
MERGED_CONFIG="$(mktemp /tmp/rackpanel-config.XXXXXX.json)"
DEPLOYMENT_STARTED=0
WAS_ACTIVE=0

cleanup() {
  rm -f "$MERGED_CONFIG"
}

restore_if_present() {
  local backup="$1"
  local target="$2"
  local mode="$3"
  if run_root test -f "$backup"; then
    run_root install -m "$mode" "$backup" "$target"
  fi
}

on_error() {
  local status="$?"
  trap - ERR
  echo
  echo "One-start installation failed (exit $status)." >&2

  if [[ "$DEPLOYMENT_STARTED" -eq 1 && -n "$BACKUP_DIR" ]]; then
    echo "Restoring the previous installation..." >&2
    restore_if_present "$BACKUP_DIR/rackpanel.py" "$APP" 0755
    restore_if_present "$BACKUP_DIR/relaylink_api.py" "$API_MODULE" 0644
    restore_if_present "$BACKUP_DIR/config.json" "$CONFIG" 0644
    restore_if_present "$BACKUP_DIR/BootLogo.png" "$LOGO" 0644
    restore_if_present "$BACKUP_DIR/rackpanel.service" "$SERVICE" 0644
    run_root systemctl daemon-reload || true
    if [[ "$WAS_ACTIVE" -eq 1 ]]; then
      run_root systemctl restart rackpanel.service || true
    fi
  fi

  run_root journalctl -u rackpanel.service -n 30 --no-pager 2>/dev/null || true
  cleanup
  exit "$status"
}
trap on_error ERR
trap cleanup EXIT

if ! command -v python3 >/dev/null 2>&1; then
  echo "==> Installing Python..."
  run_root apt-get update
  run_root apt-get install -y python3
fi

echo "==> Validating the current project version..."
python3 - "$APP_SOURCE" "$API_SOURCE" <<'PY'
import sys
from pathlib import Path

for argument in sys.argv[1:]:
    source = Path(argument)
    compile(source.read_text(), str(source), 'exec')
PY
python3 -m json.tool "$DEFAULT_CONFIG" >/dev/null
APP_HASH="$(sha256sum "$APP_SOURCE" | awk '{print $1}')"
API_HASH="$(sha256sum "$API_SOURCE" | awk '{print $1}')"

if ! python3 -c 'from PIL import Image; import psutil; from gpiozero import Button, LED' >/dev/null 2>&1; then
  echo "==> Installing Raspberry Pi runtime packages..."
  run_root apt-get update
  run_root apt-get install -y \
    python3-pil \
    python3-psutil \
    python3-gpiozero \
    fonts-dejavu-core
else
  echo "==> Runtime packages already installed."
fi

echo "==> Preparing merged configuration..."
run_root install -d -m 0755 "$INSTALL_DIR" "$STATE_DIR"
run_root python3 - "$DEFAULT_CONFIG" "$CONFIG" > "$MERGED_CONFIG" <<'PY'
import json
import secrets
import sys
from pathlib import Path

defaults_path = Path(sys.argv[1])
installed_path = Path(sys.argv[2])
defaults = json.loads(defaults_path.read_text())
installed = (
    json.loads(installed_path.read_text())
    if installed_path.is_file()
    else {}
)

def merge(base, override):
    result = dict(base)
    for key, value in override.items():
        if isinstance(value, dict) and isinstance(result.get(key), dict):
            result[key] = merge(result[key], value)
        else:
            result[key] = value
    return result

config = merge(defaults, installed)
config['boot_logo'] = '/opt/rackpanel/BootLogo.png'
control_api = config.setdefault('control_api', {})
control_api.setdefault('enabled', True)
control_api['host'] = '127.0.0.1'
control_api['port'] = 8765
if not str(control_api.get('token', '')).strip():
    control_api['token'] = secrets.token_urlsafe(32)
print(json.dumps(config, indent=2))
PY
python3 -m json.tool "$MERGED_CONFIG" >/dev/null

STAMP="$(date +%Y%m%d-%H%M%S)"
BACKUP_DIR="$INSTALL_DIR/backups/$STAMP"
run_root install -d -m 0755 "$BACKUP_DIR"

backup_if_present() {
  local source="$1"
  local name="$2"
  if run_root test -f "$source"; then
    run_root cp -a "$source" "$BACKUP_DIR/$name"
  fi
}

backup_if_present "$APP" rackpanel.py
backup_if_present "$API_MODULE" relaylink_api.py
backup_if_present "$CONFIG" config.json
backup_if_present "$LOGO" BootLogo.png
backup_if_present "$SERVICE" rackpanel.service

if run_root systemctl is-active --quiet rackpanel.service; then
  WAS_ACTIVE=1
fi
DEPLOYMENT_STARTED=1

echo "==> Installing the latest rackpanel source from this checkout..."
run_root systemctl stop rackpanel.service || true
run_root install -m 0755 "$APP_SOURCE" "$APP"
run_root install -m 0644 "$API_SOURCE" "$API_MODULE"
INSTALLED_HASH="$(run_root sha256sum "$APP" | awk '{print $1}')"
INSTALLED_API_HASH="$(run_root sha256sum "$API_MODULE" | awk '{print $1}')"
if [[ "$INSTALLED_HASH" != "$APP_HASH" || "$INSTALLED_API_HASH" != "$API_HASH" ]]; then
  echo "Installed application files do not match the current source." >&2
  false
fi
run_root install -m 0644 "$MERGED_CONFIG" "$CONFIG"
run_root install -m 0644 "$LOGO_SOURCE" "$LOGO"
run_root install -m 0644 "$SERVICE_SOURCE" "$SERVICE"
run_root touch "$TERMINAL_LOG"
run_root chmod 0644 "$TERMINAL_LOG"

echo "==> Enabling autostart and starting rackpanel..."
run_root python3 -m py_compile "$APP" "$API_MODULE"
run_root python3 -m json.tool "$CONFIG" >/dev/null
run_root systemctl daemon-reload
run_root systemctl enable rackpanel.service
run_root systemctl reset-failed rackpanel.service || true
run_root systemctl restart rackpanel.service

stable_checks=0
for _ in {1..20}; do
  if run_root systemctl is-active --quiet rackpanel.service; then
    stable_checks=$((stable_checks + 1))
    if [[ "$stable_checks" -ge 6 ]]; then
      break
    fi
  else
    stable_checks=0
  fi
  sleep 0.5
done

if [[ "$stable_checks" -lt 6 ]]; then
  echo "rackpanel.service did not remain active for 3 seconds." >&2
  false
fi

DEPLOYMENT_STARTED=0
trap - ERR

echo
echo "Rackpanel is installed and running."
echo "Source SHA-256: $APP_HASH"
echo "Backup: $BACKUP_DIR"
echo "Control API: localhost only; use the RelayLink desktop app over SSH."
run_root systemctl status rackpanel.service --no-pager -l
