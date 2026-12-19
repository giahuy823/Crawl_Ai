#!/usr/bin/env bash
set -euo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$ROOT_DIR"

echo "============================================================"
echo "  Crawl_Ai - Cai dat moi truong macOS"
echo "============================================================"

find_python() {
  local candidates=("python3.12" "python3.11" "python3" "/opt/homebrew/bin/python3" "/usr/local/bin/python3")
  for cmd in "${candidates[@]}"; do
    if command -v "$cmd" >/dev/null 2>&1; then
      if "$cmd" -c "import sys; raise SystemExit(0 if sys.version_info >= (3, 11) else 1)" >/dev/null 2>&1; then
        command -v "$cmd"
        return 0
      fi
    fi
  done
  return 1
}

if ! PYTHON_BIN="$(find_python)"; then
  echo "[LOI] Can Python 3.11 tro len tren macOS."
  echo "      Hay cai qua Homebrew: brew install python@3.12"
  exit 1
fi
echo "[OK] Su dung Python: $PYTHON_BIN ($("$PYTHON_BIN" --version))"

VENV_DIR="venv"
if [ ! -x "$VENV_DIR/bin/python" ]; then
  echo "[1/4] Dang tao moi truong ao $VENV_DIR..."
  "$PYTHON_BIN" -m venv "$VENV_DIR"
else
  echo "[1/4] Da co san $VENV_DIR, bo qua tao moi."
fi

echo "[2/4] Dang cap nhat pip va cai dat dependencies..."
"$VENV_DIR/bin/python" -m pip install --upgrade pip
"$VENV_DIR/bin/python" -m pip install -r requirements.txt

echo "[3/4] Dang cai dat Playwright Chromium cho macOS..."
"$VENV_DIR/bin/python" -m playwright install chromium

echo "[4/4] Dang kiem tra cu phap, cau hinh va unit test..."
"$VENV_DIR/bin/python" -m py_compile \
  multi_worker.py multi_worker_control.py durable_crawler.py json_crawler.py crawl_images.py login_account.py

"$VENV_DIR/bin/python" - <<'PY'
import json
from pathlib import Path
import types
import json_crawler as batch

cfg = json.loads(Path("config/crawler_config.json").read_text(encoding="utf-8"))
input_path = Path(cfg.get("input_json", "data/input/vendors.json"))
assert input_path.is_file(), f"Khong tim thay file input JSON: {input_path}"
vendors, invalid = batch.load_and_validate_vendors(str(input_path), types.SimpleNamespace(log=lambda _m: None))
print(f"[CHECK] Config OK | Vendor hop le: {len(vendors)} | Bo qua invalid: {invalid}")
PY

"$VENV_DIR/bin/python" -m unittest tests.test_durable_crawler tests.test_multi_worker

echo ""
echo "============================================================"
echo "  CAI DAT THANH CONG TREN MACOS!"
echo "  Buoc tiep theo (dang nhap Google cho 2 worker):"
echo "    ./venv/bin/python login_account.py --worker 1"
echo "    ./venv/bin/python login_account.py --worker 2"
echo "  Sau do chay Multi-Worker:"
echo "    ./venv/bin/python multi_worker.py --workers 2 --limit 1000"
echo "============================================================"
