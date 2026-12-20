#!/usr/bin/env bash
set -euo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$ROOT_DIR"

echo "============================================================"
echo "  Crawl_Ai - Cai dat moi truong macOS"
echo "============================================================"

find_python() {
  local candidates=(
    "python3.12" "python3.13" "python3.11"
    "/opt/homebrew/opt/python@3.12/bin/python3.12"
    "/opt/homebrew/opt/python@3.13/bin/python3.13"
    "/opt/homebrew/opt/python@3.11/bin/python3.11"
    "/usr/local/opt/python@3.12/bin/python3.12"
    "/usr/local/opt/python@3.13/bin/python3.13"
    "/usr/local/opt/python@3.11/bin/python3.11"
    "python3" "/opt/homebrew/bin/python3" "/usr/local/bin/python3"
  )
  for cmd in "${candidates[@]}"; do
    if command -v "$cmd" >/dev/null 2>&1; then
      if "$cmd" -c "import sys; raise SystemExit(0 if (3, 11) <= sys.version_info < (3, 14) else 1)" >/dev/null 2>&1; then
        command -v "$cmd"
        return 0
      fi
    fi
  done
  return 1
}

VENV_DIR="venv"
if [ -x "$VENV_DIR/bin/python" ]; then
  if ! "$VENV_DIR/bin/python" -c "import sys; raise SystemExit(0 if (3, 11) <= sys.version_info < (3, 14) else 1)" >/dev/null 2>&1; then
    echo "[!] $VENV_DIR hien tai khong nam trong Python 3.11-3.13, dang tao lai..."
    rm -rf "$VENV_DIR"
  fi
fi

if [ ! -x "$VENV_DIR/bin/python" ]; then
  if PYTHON_BIN="$(find_python)"; then
    echo "[1/4] Su dung Python: $PYTHON_BIN ($("$PYTHON_BIN" --version))"
    echo "[1/4] Dang tao moi truong ao $VENV_DIR..."
    "$PYTHON_BIN" -m venv "$VENV_DIR"
  else
    echo "[1/4] Khong co Python 3.11-3.13 san; dang tu tai Python 3.12 qua uv (khong can sudo)..."
    UV_BIN="${HOME}/.local/bin/uv"
    if command -v uv >/dev/null 2>&1; then
      UV_BIN="$(command -v uv)"
    elif [ ! -x "$UV_BIN" ]; then
      curl -LsSf https://astral.sh/uv/install.sh | sh
    fi
    "$UV_BIN" python install 3.12
    "$UV_BIN" venv "$VENV_DIR" --python 3.12 --seed
  fi
else
  echo "[1/4] Da co san $VENV_DIR ($("$VENV_DIR/bin/python" --version)), bo qua tao moi."
fi

echo "[2/4] Dang cap nhat pip va cai dat dependencies..."
"$VENV_DIR/bin/python" -m pip install --upgrade pip
"$VENV_DIR/bin/python" -m pip install -r requirements.txt

echo "[3/4] Dang cai dat Playwright Chromium & crawl4ai-setup..."
"$VENV_DIR/bin/python" -m playwright install chromium
if [ -x "$VENV_DIR/bin/crawl4ai-setup" ]; then
  "$VENV_DIR/bin/crawl4ai-setup" || true
fi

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
