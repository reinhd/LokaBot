@echo off
chcp 65001 >nul
title LokaBot — 1-Click Setup & Start
cd /d "%~dp0"

echo ==================================================
echo        LokaBot Recorder - 1-Click Setup ^& Start
echo ==================================================
echo.

where python >nul 2>nul
if errorlevel 1 (
    echo [ERROR] Python tidak ditemukan di PATH.
    echo Instal Python 3.10+ dari https://www.python.org/downloads/ dan centang "Add Python to PATH".
    pause
    exit /b 1
)

if not exist ".venv\Scripts\python.exe" (
    echo [1/4] Membuat Virtual Environment (.venv)...
    python -m venv .venv
    if errorlevel 1 (
        echo [ERROR] Gagal membuat .venv!
        pause
        exit /b 1
    )
) else (
    echo [1/4] Virtual Environment (.venv) sudah tersedia.
)

echo [2/4] Memasang / memperbarui dependensi Python...
".venv\Scripts\python.exe" -m pip install --upgrade pip --quiet
".venv\Scripts\python.exe" -m pip install -r requirements.txt
if errorlevel 1 (
    echo [ERROR] Gagal menginstal dependensi dari requirements.txt!
    pause
    exit /b 1
)

echo [3/4] Memeriksa FFmpeg...
where ffmpeg >nul 2>nul
if errorlevel 1 (
    if not exist "bin\ffmpeg.exe" (
        echo [WARN] FFmpeg belum ditemukan. Mencoba instal via winget...
        where winget >nul 2>nul
        if not errorlevel 1 (
            winget install -e --id Gyan.FFmpeg --accept-source-agreements --accept-package-agreements
        ) else (
            echo [WARN] Winget tidak tersedia. Pasang FFmpeg manual atau salin ffmpeg.exe ^& ffprobe.exe ke folder bin\
        )
    ) else (
        echo [OK] FFmpeg portable ditemukan di folder bin\
    )
) else (
    echo [OK] FFmpeg terdeteksi di sistem.
)

echo [4/4] Menjalankan LokaBot Web Panel di http://127.0.0.1:8000 ...
echo       Browser akan dibuka otomatis. Tekan Ctrl+C untuk berhenti.
echo.
start "" cmd /c "timeout /t 3 /nobreak >nul && start http://127.0.0.1:8000"
".venv\Scripts\python.exe" web_panel.py

pause
