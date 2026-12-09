#!/usr/bin/env bash
set -euo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT_DIR"

RUN_DIR="${1:-data/multi_worker/active}"
if [ ! -d "$RUN_DIR/merged" ]; then
  echo "[ERR] Khong tim thay thu muc ket qua: $RUN_DIR/merged" >&2
  exit 1
fi

mkdir -p exports
STAMP="$(date -u +%Y%m%d_%H%M%S)"
NAME="$(basename "$RUN_DIR")"
ARCHIVE="exports/${NAME}_${STAMP}.tar.gz"

ITEMS=("$RUN_DIR/merged")
[ -f "$RUN_DIR/manifest.json" ] && ITEMS+=("$RUN_DIR/manifest.json")
[ -f "$RUN_DIR/merged-checksums.json" ] && ITEMS+=("$RUN_DIR/merged-checksums.json")

tar -czf "$ARCHIVE" "${ITEMS[@]}"
echo "[OK] Da dong goi: $ARCHIVE"
