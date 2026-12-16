#!/usr/bin/env bash
# Single-command bootstrap for the Unpack server (fresh clone -> ready to run `unpack server up`).
# Selects a supported Python (3.11-3.13), creates .venv, installs dependencies, and runs `unpack server setup`.

set -euo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT_DIR"

pick_python() {
  for cand in python3.13 python3.12 python3.11 python3; do
    if command -v "$cand" >/dev/null 2>&1; then
      if "$cand" -c 'import sys; raise SystemExit(0 if (3, 11) <= sys.version_info[:2] <= (3, 13) else 1)' 2>/dev/null; then
        echo "$cand"
        return 0
      fi
    fi
  done
  return 1
}

PYTHON_BIN="${UNPACK_PYTHON:-}"
if [[ -z "$PYTHON_BIN" ]]; then
  if ! PYTHON_BIN="$(pick_python)"; then
    echo "Error: Unpack requires Python 3.11, 3.12, or 3.13 (Homebrew's default python3 may be 3.14+/3.15)." >&2
    echo "Install Python 3.13 (e.g. 'brew install python@3.13') or pass UNPACK_PYTHON=/path/to/python3.13." >&2
    exit 1
  fi
fi

echo "Using Python: $($PYTHON_BIN --version) ($PYTHON_BIN)"

if [[ ! -d "$ROOT_DIR/.venv" ]]; then
  echo "Creating virtual environment at .venv..."
  "$PYTHON_BIN" -m venv "$ROOT_DIR/.venv"
fi

echo "Installing Unpack dependencies into .venv..."
"$ROOT_DIR/.venv/bin/python" -m pip install --upgrade pip >/dev/null
"$ROOT_DIR/.venv/bin/python" -m pip install -e ".[dev]"

exec "$ROOT_DIR/.venv/bin/unpack" server setup "$@"
