#!/usr/bin/env bash
set -euo pipefail

SOURCE_DIR="$(cd "$(dirname "$0")" && pwd)"
exec "$SOURCE_DIR/../one_start_fix.sh" "$@"
