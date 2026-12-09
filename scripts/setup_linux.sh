#!/usr/bin/env bash
set -euo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT_DIR"

PYTHON_BIN="${PYTHON_BIN:-python3}"
VENV_DIR="${VENV_DIR:-.venv}"

if [ ! -x "$VENV_DIR/bin/python" ]; then
  "$PYTHON_BIN" -m venv "$VENV_DIR"
fi

"$VENV_DIR/bin/python" -m pip install --upgrade pip
"$VENV_DIR/bin/python" -m pip install -r requirements.txt

if command -v sudo >/dev/null 2>&1 && sudo -n true 2>/dev/null; then
  sudo "$VENV_DIR/bin/python" -m playwright install-deps chromium || true
elif [ "$(id -u)" -eq 0 ]; then
  "$VENV_DIR/bin/python" -m playwright install-deps chromium || true
fi
"$VENV_DIR/bin/python" -m playwright install chromium

"$VENV_DIR/bin/python" -m py_compile \
  multi_worker.py multi_worker_control.py durable_crawler.py json_crawler.py crawl_images.py login_account.py

"$VENV_DIR/bin/python" - <<'PY'
import json
from pathlib import Path
import types
import json_crawler as batch

cfg = json.loads(Path("config/crawler_config.json").read_text(encoding="utf-8"))
input_path = Path(cfg.get("input_json", "data/input/vendors.json"))
assert input_path.is_file(), f"Missing input JSON: {input_path}"
vendors, invalid = batch.load_and_validate_vendors(str(input_path), types.SimpleNamespace(log=lambda _m: None))
print(f"[CHECK] Config OK | Valid vendors: {len(vendors)} | Skipped invalid: {invalid}")
PY

"$VENV_DIR/bin/python" -m unittest tests.test_durable_crawler tests.test_multi_worker
echo "[OK] Moi truong Linux da san sang."
