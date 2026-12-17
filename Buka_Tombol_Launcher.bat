@echo off
title LokaBot Launcher
cd /d "%~dp0"
where pythonw >nul 2>nul
if %errorlevel%==0 (
    start "" pythonw "%~dp0LokaBot_Launcher.pyw"
    exit /b
)
where python >nul 2>nul
if %errorlevel%==0 (
    start "" python "%~dp0LokaBot_Launcher.pyw"
    exit /b
)
echo [ERROR] Python 3.9+ belum terpasang! Unduh di https://www.python.org/downloads/ (centang Add Python to PATH).
pause
