#!/usr/bin/env bash
set -e
cd "$(dirname "$0")"

echo "=================================================="
echo "      LokaBot Recorder - 1-Click Setup & Start    "
echo "=================================================="

if ! command -v python3 >/dev/null 2>&1; then
  echo "[ERROR] python3 belum terpasang. Jalankan: sudo apt update && sudo apt install -y python3 python3-venv python3-pip"
  exit 1
fi

if ! command -v ffmpeg >/dev/null 2>&1; then
  echo "[INFO] FFmpeg belum ditemukan. Mencoba instal otomatis..."
  if command -v apt-get >/dev/null 2>&1; then
    sudo apt-get update && sudo apt-get install -y ffmpeg python3-venv
  else
    echo "[WARN] Silakan instal ffmpeg secara manual agar fitur watermark & kompresi berjalan."
  fi
fi

if [ ! -f ".venv/bin/python" ]; then
  echo "[1/3] Membuat virtual environment (.venv)..."
  python3 -m venv .venv
fi

echo "[2/3] Menginstal dependensi Python..."
.venv/bin/python -m pip install --upgrade pip --quiet
.venv/bin/python -m pip install -r requirements.txt
echo "[2.5/3] Menyiapkan browser Chromium untuk fitur Login Akun TikTok (QR)..."
.venv/bin/python -m playwright install chromium || echo "[WARN] Instalasi Chromium Playwright dilewati."

echo "[3/3] Menjalankan LokaBot Web Panel di http://0.0.0.0:8000 ..."
exec .venv/bin/python web_panel.py
