@echo off
:: One-time setup: make .venv in this folder and install requirements.txt.
:: Run again any time to repair or update the venv.
cd /d "%~dp0"

where py >nul 2>&1
if %errorlevel% equ 0 (
    set "PYTHON=py -3"
) else (
    where python >nul 2>&1
    if errorlevel 1 (
        echo Python not found. Install Python 3.10+ from https://www.python.org/downloads/
        echo and tick "Add python.exe to PATH" in the installer.
        pause
        exit /b 1
    )
    set "PYTHON=python"
)

if not exist ".venv\Scripts\python.exe" (
    echo Creating .venv ...
    %PYTHON% -m venv .venv
    if errorlevel 1 goto :fail
)

echo Installing packages ...
".venv\Scripts\python.exe" -m pip install --upgrade pip
".venv\Scripts\python.exe" -m pip install -r requirements.txt
if errorlevel 1 goto :fail

echo.
echo Setup done. Double-click multistream_hud.bat to start the HUD.
pause
exit /b 0

:fail
echo.
echo Setup failed. Read the error above.
pause
exit /b 1
