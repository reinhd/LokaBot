@echo off
chcp 65001 >nul
title LokaBot — Rollback Patch Terakhir
cd /d "%~dp0"

if exist "..\.venv\Scripts\python.exe" (
    "..\.venv\Scripts\python.exe" apply_patch.py --rollback
    goto :done
)
if exist "..\LokaBot-Recorder\.venv\Scripts\python.exe" (
    "..\LokaBot-Recorder\.venv\Scripts\python.exe" apply_patch.py --rollback
    goto :done
)
python apply_patch.py --rollback

:done
echo.
pause
