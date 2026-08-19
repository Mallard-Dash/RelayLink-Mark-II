#!/usr/bin/env bash
set -Eeuo pipefail

SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
APP_SOURCE="$SCRIPT_DIR/relaylink_panel.py"
CONTROL_API_SOURCE="$SCRIPT_DIR/relaylink_control_api.py"
CORE_SOURCE="$SCRIPT_DIR/relaylink_core.py"
DISPLAY_SOURCE="$SCRIPT_DIR/relaylink_display.py"
TERMINAL_SOURCE="$SCRIPT_DIR/relaylink_terminal.py"
SOUND_SOURCE="$SCRIPT_DIR/relaylink_sound.py"
SETTINGS_SOURCE="$SCRIPT_DIR/relaylink_settings.py"
TAKEOVER_SOURCE="$SCRIPT_DIR/system/relaylink-display-takeover.sh"
UDEV_SOURCE="$SCRIPT_DIR/system/90-relaylink-input.rules"
SYSTEM_SETUP_SOURCE="$SCRIPT_DIR/system/relaylink-system-setup.sh"
DEFAULT_CONFIG="$SCRIPT_DIR/config.example.json"
SERVICE_SOURCE="$SCRIPT_DIR/system/rackpanel.service"

INSTALL_DIR="/opt/rackpanel"
APP="$INSTALL_DIR/rackpanel.py"
CONTROL_API_MODULE="$INSTALL_DIR/relaylink_control_api.py"
CORE_MODULE="$INSTALL_DIR/relaylink_core.py"
DISPLAY_MODULE="$INSTALL_DIR/relaylink_display.py"
TERMINAL_MODULE="$INSTALL_DIR/relaylink_terminal.py"
SOUND_MODULE="$INSTALL_DIR/relaylink_sound.py"
SETTINGS_MODULE="$INSTALL_DIR/relaylink_settings.py"
TAKEOVER_SCRIPT="$INSTALL_DIR/relaylink-display-takeover.sh"
SYSTEM_SETUP_SCRIPT="$INSTALL_DIR/relaylink-system-setup.sh"
UDEV_RULE="/etc/udev/rules.d/90-relaylink-input.rules"
CONFIG="$INSTALL_DIR/config.json"
SERVICE="/etc/systemd/system/rackpanel.service"
STATE_DIR="/var/lib/rackpanel"

if [[ "$#" -ne 0 ]]; then
  echo "Usage: $0" >&2
  exit 2
fi

for required in "$APP_SOURCE" "$CONTROL_API_SOURCE" "$CORE_SOURCE" "$DISPLAY_SOURCE" "$TERMINAL_SOURCE" "$SOUND_SOURCE" "$SETTINGS_SOURCE" "$TAKEOVER_SOURCE" "$UDEV_SOURCE" "$SYSTEM_SETUP_SOURCE" "$DEFAULT_CONFIG" "$SERVICE_SOURCE"; do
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
  echo "RelayLink installation failed (exit $status)." >&2

  if [[ "$DEPLOYMENT_STARTED" -eq 1 && -n "$BACKUP_DIR" ]]; then
    echo "Restoring the previous installation..." >&2
    restore_if_present "$BACKUP_DIR/rackpanel.py" "$APP" 0755
    restore_if_present "$BACKUP_DIR/relaylink_control_api.py" "$CONTROL_API_MODULE" 0644
    restore_if_present "$BACKUP_DIR/relaylink_core.py" "$CORE_MODULE" 0644
    restore_if_present "$BACKUP_DIR/relaylink_display.py" "$DISPLAY_MODULE" 0644
    restore_if_present "$BACKUP_DIR/relaylink_terminal.py" "$TERMINAL_MODULE" 0644
    restore_if_present "$BACKUP_DIR/relaylink_sound.py" "$SOUND_MODULE" 0644
    restore_if_present "$BACKUP_DIR/relaylink_settings.py" "$SETTINGS_MODULE" 0644
    restore_if_present "$BACKUP_DIR/relaylink-display-takeover.sh" "$TAKEOVER_SCRIPT" 0755
    restore_if_present "$BACKUP_DIR/relaylink-system-setup.sh" "$SYSTEM_SETUP_SCRIPT" 0755
    restore_if_present "$BACKUP_DIR/90-relaylink-input.rules" "$UDEV_RULE" 0644
    restore_if_present "$BACKUP_DIR/config.json" "$CONFIG" 0644
    restore_if_present "$BACKUP_DIR/rackpanel.service" "$SERVICE" 0644
    run_root /bin/sh "$SYSTEM_SETUP_SOURCE" rollback-console "$BACKUP_DIR" || true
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
python3 - "$APP_SOURCE" "$CONTROL_API_SOURCE" "$CORE_SOURCE" "$DISPLAY_SOURCE" "$TERMINAL_SOURCE" "$SOUND_SOURCE" "$SETTINGS_SOURCE" <<'PY'
import sys
from pathlib import Path

for argument in sys.argv[1:]:
    source = Path(argument)
    compile(source.read_text(), str(source), 'exec')
PY
sh -n "$TAKEOVER_SOURCE"
sh -n "$SYSTEM_SETUP_SOURCE"
python3 -m json.tool "$DEFAULT_CONFIG" >/dev/null
APP_HASH="$(sha256sum "$APP_SOURCE" | awk '{print $1}')"
CONTROL_API_HASH="$(sha256sum "$CONTROL_API_SOURCE" | awk '{print $1}')"
CORE_HASH="$(sha256sum "$CORE_SOURCE" | awk '{print $1}')"
DISPLAY_HASH="$(sha256sum "$DISPLAY_SOURCE" | awk '{print $1}')"
TERMINAL_HASH="$(sha256sum "$TERMINAL_SOURCE" | awk '{print $1}')"
SOUND_HASH="$(sha256sum "$SOUND_SOURCE" | awk '{print $1}')"
SETTINGS_HASH="$(sha256sum "$SETTINGS_SOURCE" | awk '{print $1}')"
SYSTEM_SETUP_HASH="$(sha256sum "$SYSTEM_SETUP_SOURCE")"
SYSTEM_SETUP_HASH="${SYSTEM_SETUP_HASH%% *}"

if ! python3 -c 'from PIL import Image; import psutil, pyte, evdev; from gpiozero import Button, DigitalInputDevice, LED, RotaryEncoder, TonalBuzzer' >/dev/null 2>&1; then
  echo "==> Installing Raspberry Pi runtime packages..."
  run_root apt-get update
  run_root apt-get install -y \
    python3-pil \
    python3-psutil \
    python3-gpiozero \
    python3-evdev \
    python3-pyte \
    fonts-dejavu-core
else
  echo "==> Runtime packages already installed."
fi

echo "==> Preparing unprivileged RelayLink runtime..."
run_root /bin/sh "$SYSTEM_SETUP_SOURCE" ensure-user "$INSTALL_DIR" "$STATE_DIR"

echo "==> Preparing merged configuration..."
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
config["display_rotation"] = 180
config["boot_hold_seconds"] = max(1.4, float(config.get("boot_hold_seconds", 1.4)))
if not isinstance(config.get("led_gpios"), dict):
    config["led_gpios"] = defaults["led_gpios"]
if not isinstance(config.get("encoder_gpios"), dict):
    config["encoder_gpios"] = defaults["encoder_gpios"]
for obsolete in ("button_gpio", "led_pairs", "terminal_file", "prometheus_refresh_seconds", "boot_logo"):
    config.pop(obsolete, None)
for obsolete in ("temp_warning", "temp_critical"):
    config.get("thresholds", {}).pop(obsolete, None)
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
backup_if_present "$CONTROL_API_MODULE" relaylink_control_api.py
backup_if_present "$CORE_MODULE" relaylink_core.py
backup_if_present "$DISPLAY_MODULE" relaylink_display.py
backup_if_present "$TERMINAL_MODULE" relaylink_terminal.py
backup_if_present "$SOUND_MODULE" relaylink_sound.py
backup_if_present "$SETTINGS_MODULE" relaylink_settings.py
backup_if_present "$TAKEOVER_SCRIPT" relaylink-display-takeover.sh
backup_if_present "$SYSTEM_SETUP_SCRIPT" relaylink-system-setup.sh
backup_if_present "$UDEV_RULE" 90-relaylink-input.rules
backup_if_present "$CONFIG" config.json
backup_if_present "$SERVICE" rackpanel.service

if run_root systemctl is-active --quiet rackpanel.service; then
  WAS_ACTIVE=1
fi
DEPLOYMENT_STARTED=1
run_root /bin/sh "$SYSTEM_SETUP_SOURCE" prepare-console "$BACKUP_DIR"

echo "==> Installing the current RelayLink source from this checkout..."
run_root systemctl stop rackpanel.service || true
run_root install -m 0755 "$APP_SOURCE" "$APP"
run_root install -m 0644 "$CONTROL_API_SOURCE" "$CONTROL_API_MODULE"
run_root install -m 0644 "$CORE_SOURCE" "$CORE_MODULE"
run_root install -m 0644 "$DISPLAY_SOURCE" "$DISPLAY_MODULE"
run_root install -m 0644 "$TERMINAL_SOURCE" "$TERMINAL_MODULE"
run_root install -m 0644 "$SOUND_SOURCE" "$SOUND_MODULE"
run_root install -m 0644 "$SETTINGS_SOURCE" "$SETTINGS_MODULE"
run_root install -m 0755 "$TAKEOVER_SOURCE" "$TAKEOVER_SCRIPT"
run_root install -m 0755 "$SYSTEM_SETUP_SOURCE" "$SYSTEM_SETUP_SCRIPT"
run_root install -m 0644 "$UDEV_SOURCE" "$UDEV_RULE"
run_root udevadm control --reload-rules
run_root udevadm trigger --subsystem-match=input --action=add || true
INSTALLED_HASH="$(run_root sha256sum "$APP" | awk '{print $1}')"
INSTALLED_CONTROL_API_HASH="$(run_root sha256sum "$CONTROL_API_MODULE" | awk '{print $1}')"
INSTALLED_CORE_HASH="$(run_root sha256sum "$CORE_MODULE" | awk '{print $1}')"
INSTALLED_DISPLAY_HASH="$(run_root sha256sum "$DISPLAY_MODULE" | awk '{print $1}')"
INSTALLED_TERMINAL_HASH="$(run_root sha256sum "$TERMINAL_MODULE" | awk '{print $1}')"
INSTALLED_SOUND_HASH="$(run_root sha256sum "$SOUND_MODULE" | awk '{print $1}')"
INSTALLED_SETTINGS_HASH="$(run_root sha256sum "$SETTINGS_MODULE" | awk '{print $1}')"
INSTALLED_SYSTEM_SETUP_HASH="$(run_root sha256sum "$SYSTEM_SETUP_SCRIPT")"
INSTALLED_SYSTEM_SETUP_HASH="${INSTALLED_SYSTEM_SETUP_HASH%% *}"
if [[ "$INSTALLED_HASH" != "$APP_HASH" || "$INSTALLED_CONTROL_API_HASH" != "$CONTROL_API_HASH" || "$INSTALLED_CORE_HASH" != "$CORE_HASH" || "$INSTALLED_DISPLAY_HASH" != "$DISPLAY_HASH" || "$INSTALLED_TERMINAL_HASH" != "$TERMINAL_HASH" || "$INSTALLED_SOUND_HASH" != "$SOUND_HASH" || "$INSTALLED_SETTINGS_HASH" != "$SETTINGS_HASH" || "$INSTALLED_SYSTEM_SETUP_HASH" != "$SYSTEM_SETUP_HASH" ]]; then
  echo "Installed application files do not match the current source." >&2
  false
fi
run_root install -o relaylink -g relaylink -m 0640 "$MERGED_CONFIG" "$CONFIG"
run_root install -m 0644 "$SERVICE_SOURCE" "$SERVICE"

echo "==> Enabling autostart and starting rackpanel..."
run_root python3 -m py_compile "$APP" "$CONTROL_API_MODULE" "$CORE_MODULE" "$DISPLAY_MODULE" "$TERMINAL_MODULE" "$SOUND_MODULE" "$SETTINGS_MODULE"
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
echo "RelayLink is installed and running."
echo "Source SHA-256: $APP_HASH"
echo "Backup: $BACKUP_DIR"
echo "Console rollback: sudo $SYSTEM_SETUP_SCRIPT rollback-console $BACKUP_DIR"
echo "Reboot once to apply the cleaned boot console command line from earliest boot."
echo "Control API: localhost only; use the RelayLink desktop app over SSH."
run_root systemctl status rackpanel.service --no-pager -l
