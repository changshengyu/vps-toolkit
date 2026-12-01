#!/usr/bin/env bash
set -euo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
. "$ROOT_DIR/lib/common.sh"

case "${1:-}" in
    -h | --help) require_command python3 ;;
    *) require_root; ensure_packages python3 ;;
esac
exec python3 "$ROOT_DIR/lib/deploy/ss_repair.py" "$@"
