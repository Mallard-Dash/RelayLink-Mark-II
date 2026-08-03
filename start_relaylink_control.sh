#!/usr/bin/env bash
set -euo pipefail

SOURCE_DIR="$(cd "$(dirname "$0")" && pwd)"

command -v python3 >/dev/null 2>&1 || { echo "Python 3 saknas." >&2; exit 1; }
command -v ssh >/dev/null 2>&1 || { echo "OpenSSH-klienten saknas." >&2; exit 1; }

exec python3 "$SOURCE_DIR/relaylink-control/app.py" "$@"
