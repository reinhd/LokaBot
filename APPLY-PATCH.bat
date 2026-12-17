@echo off
chcp 65001 >nul
title LokaBot v5 — 1-Click Patch Updater
cd /d "%~dp0"

echo Pastikan server LokaBot sedang TIDAK berjalan (Stop dulu jika masih nyala).
echo.

if exist "..\.venv\Scripts\python.exe" (
    "..\.venv\Scripts\python.exe" apply_patch.py
    goto :done
)
if exist "..\LokaBot-Recorder\.venv\Scripts\python.exe" (
    "..\LokaBot-Recorder\.venv\Scripts\python.exe" apply_patch.py
    goto :done
)
where python >nul 2>nul
if errorlevel 1 (
    echo [ERROR] Python tidak ditemukan di PATH.
    pause
    exit /b 1
)
python apply_patch.py

:done
echo.
pause
