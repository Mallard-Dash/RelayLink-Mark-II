#!/bin/sh
set -eu

command=${1:-}

ensure_user() {
  install_dir=$1
  state_dir=$2
  for group in video render input gpio systemd-journal; do
    if ! getent group "$group" >/dev/null; then
      groupadd --system "$group"
    fi
  done
  if ! id relaylink >/dev/null 2>&1; then
    useradd \
      --system \
      --create-home \
      --home-dir /var/lib/relaylink \
      --shell /bin/bash \
      relaylink
  fi
  usermod -a -G video,render,input,gpio,systemd-journal relaylink
  install -d -o relaylink -g relaylink -m 0750 \
    "$install_dir" "$state_dir" /var/lib/relaylink
  chown -R relaylink:relaylink "$state_dir"
}

prepare_console() {
  backup_dir=$1
  getty_state=$(systemctl is-enabled getty@tty1.service 2>/dev/null || true)
  printf '%s\n' "$getty_state" > "$backup_dir/getty-state"
  systemctl disable --now getty@tty1.service >/dev/null 2>&1 || true
  systemctl mask --force getty@tty1.service >/dev/null

  default_target=$(systemctl get-default 2>/dev/null || true)
  printf "%s\n" "$default_target" > "$backup_dir/default-target"
  systemctl set-default multi-user.target >/dev/null

  if systemctl list-unit-files display-manager.service --no-legend 2>/dev/null | grep -q .; then
    display_state=$(systemctl is-enabled display-manager.service 2>/dev/null || true)
    display_active=$(systemctl is-active display-manager.service 2>/dev/null || true)
    printf "%s\n" "$display_state" > "$backup_dir/display-manager-state"
    printf "%s\n" "$display_active" > "$backup_dir/display-manager-active"
    systemctl disable --now display-manager.service >/dev/null 2>&1 || true
    systemctl mask --force display-manager.service >/dev/null
    echo "DISPLAY: disabled desktop display manager"
  fi

  for old_service in \
    loki-rackpanel.service \
    rackpanel-v2.service \
    relaylink-display.service
  do
    if systemctl list-unit-files "$old_service" --no-legend 2>/dev/null | grep -q .; then
      systemctl disable --now "$old_service" >/dev/null 2>&1 || true
      echo "DISPLAY: disabled legacy service $old_service"
    fi
  done

  cmdline_path=""
  for candidate in /boot/firmware/cmdline.txt /boot/cmdline.txt; do
    if [ -f "$candidate" ]; then
      cmdline_path=$candidate
      break
    fi
  done
  if [ -n "$cmdline_path" ]; then
    cp -a "$cmdline_path" "$backup_dir/boot-cmdline.txt"
    printf '%s\n' "$cmdline_path" > "$backup_dir/boot-cmdline-path"
    python3 - "$cmdline_path" <<'PY'
import os
import sys
from pathlib import Path

path = Path(sys.argv[1])
tokens = path.read_text().strip().split()
filtered = [
    token
    for token in tokens
    if token != "console=tty1"
    and not token.startswith("fbcon=map:")
    and not token.startswith("fbcon=rotate:")
]
temporary = path.with_name(path.name + ".relaylink.tmp")
temporary.write_text(" ".join(filtered) + "\n")
os.chmod(temporary, path.stat().st_mode & 0o777)
temporary.replace(path)
PY
    echo "DISPLAY: removed tty1/fbcon mapping from $cmdline_path"
  fi
}

rollback_console() {
  backup_dir=$1
  if [ -f "$backup_dir/boot-cmdline-path" ] && [ -f "$backup_dir/boot-cmdline.txt" ]; then
    cmdline_path=$(cat "$backup_dir/boot-cmdline-path")
    install -m 0644 "$backup_dir/boot-cmdline.txt" "$cmdline_path"
  fi
  if [ -f "$backup_dir/default-target" ]; then
    default_target=$(cat "$backup_dir/default-target")
    if [ -n "$default_target" ]; then
      systemctl set-default "$default_target" >/dev/null 2>&1 || true
    fi
  fi
  if [ -f "$backup_dir/display-manager-state" ]; then
    display_state=$(cat "$backup_dir/display-manager-state")
    systemctl unmask display-manager.service >/dev/null 2>&1 || true
    if [ "$display_state" = enabled ]; then
      systemctl enable display-manager.service >/dev/null 2>&1 || true
    fi
    if [ "$(cat "$backup_dir/display-manager-active" 2>/dev/null || true)" = active ]; then
      systemctl start display-manager.service >/dev/null 2>&1 || true
    fi
  fi
  getty_state=$(cat "$backup_dir/getty-state" 2>/dev/null || printf unknown)
  case "$getty_state" in
    masked|masked-runtime)
      ;;
    enabled)
      systemctl unmask getty@tty1.service >/dev/null 2>&1 || true
      systemctl enable getty@tty1.service >/dev/null 2>&1 || true
      ;;
    *)
      systemctl unmask getty@tty1.service >/dev/null 2>&1 || true
      ;;
  esac
}

case "$command" in
  ensure-user)
    [ "$#" -eq 3 ] || exit 2
    ensure_user "$2" "$3"
    ;;
  prepare-console)
    [ "$#" -eq 2 ] || exit 2
    prepare_console "$2"
    ;;
  rollback-console)
    [ "$#" -eq 2 ] || exit 2
    rollback_console "$2"
    ;;
  *)
    echo "usage: $0 ensure-user INSTALL_DIR STATE_DIR | prepare-console BACKUP_DIR | rollback-console BACKUP_DIR" >&2
    exit 2
    ;;
esac
