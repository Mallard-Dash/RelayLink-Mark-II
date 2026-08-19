#!/bin/sh
set -eu

CONFIG=${1:-/opt/rackpanel/config.json}
FRAMEBUFFER=$(
  python3 -c 'import json,sys; print(json.load(open(sys.argv[1])).get("framebuffer", "/dev/fb0"))' "$CONFIG"
)
OWNER=$(
  python3 -c 'import json,sys; print(json.load(open(sys.argv[1])).get("terminal_user", "relaylink"))' "$CONFIG"
)

if [ ! -c "$FRAMEBUFFER" ]; then
  echo "DISPLAY: TFT framebuffer missing: $FRAMEBUFFER" >&2
  exit 1
fi

if ! id "$OWNER" >/dev/null 2>&1; then
  echo "DISPLAY: configured owner does not exist: $OWNER" >&2
  exit 1
fi
# fbcon is a kernel client, not a normal process. Detaching every framebuffer
# console prevents kernel/TTY writes to both the TFT and the app-owned mirror.
for console in /sys/class/vtconsole/vtcon*; do
  [ -r "$console/name" ] || continue
  name=$(cat "$console/name")
  case "$name" in
    *frame\ buffer*|*framebuffer*)
      if [ -w "$console/bind" ] && [ "$(cat "$console/bind")" = "1" ]; then
        echo 0 > "$console/bind"
        echo "DISPLAY: detached fbcon $console ($name)"
      fi
      ;;
  esac
done

if [ -w /sys/class/graphics/fbcon/cursor_blink ]; then
  echo 0 > /sys/class/graphics/fbcon/cursor_blink
fi

# Refuse to race another userspace framebuffer writer. The application also
# holds an exclusive advisory lock for duplicate RelayLink processes.
if command -v fuser >/dev/null 2>&1; then
  owners=$(fuser "$FRAMEBUFFER" 2>/dev/null || true)
  if [ -n "$owners" ]; then
    echo "DISPLAY: another process owns $FRAMEBUFFER:$owners" >&2
    exit 1
  fi
fi

chown "$OWNER:$OWNER" "$FRAMEBUFFER"
chmod 0600 "$FRAMEBUFFER"

echo "DISPLAY: fbcon detached; $FRAMEBUFFER reserved for RelayLink user $OWNER (0600)"
