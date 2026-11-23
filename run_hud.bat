@echo off
:: Double-click to start the YT Multistream HUD as admin, with no console window.
:: pythonw.exe runs Python without a console; errors go to logs\sys_logs\.
cd /d "%~dp0"

if not exist ".venv\Scripts\pythonw.exe" (
    echo .venv not found in this folder. Run setup.bat first.
    pause
    exit /b 1
)

:: Ask Windows for admin (UAC) and start pythonw hidden; this window closes at once.
powershell -NoProfile -WindowStyle Hidden -Command "Start-Process -FilePath '%~dp0.venv\Scripts\pythonw.exe' -ArgumentList '\"%~dp0yt_multistream_hud.py\"' -WorkingDirectory '%~dp0' -Verb RunAs"
