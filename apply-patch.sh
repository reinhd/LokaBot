#!/usr/bin/env bash
set -e
cd "$(dirname "$0")"

echo "Pastikan service/server LokaBot sedang berhenti sebelum patch."
echo ""

if [ -x "../.venv/bin/python" ]; then
  ../.venv/bin/python apply_patch.py "$@"
elif [ -x "../LokaBot-Recorder/.venv/bin/python" ]; then
  ../LokaBot-Recorder/.venv/bin/python apply_patch.py "$@"
elif command -v python3 >/dev/null 2>&1; then
  python3 apply_patch.py "$@"
else
  echo "[ERROR] python3 tidak ditemukan."
  exit 1
fi
