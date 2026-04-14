@echo off
setlocal
cd /d "%~dp0"

where uv >nul 2>&1
if errorlevel 1 (
    echo uv is not on PATH. Install it from https://docs.astral.sh/uv/ first.
    exit /b 1
)

rem Ensure a venv exists. Prefer .venv, but reuse existing venv\ if found.
if exist ".venv\Scripts\python.exe" (
    set "VIRTUAL_ENV=%CD%\.venv"
) else if exist "venv\Scripts\python.exe" (
    set "VIRTUAL_ENV=%CD%\venv"
) else (
    echo Creating .venv with uv...
    uv venv
    set "VIRTUAL_ENV=%CD%\.venv"
)

echo Installing dependencies into %VIRTUAL_ENV%...
uv pip install -r requirements.txt pyinstaller
if errorlevel 1 (
    echo Dependency install failed.
    exit /b 1
)

echo Building...
uv run pyinstaller --onefile --windowed --name SquatReminder squat_reminder.py
if errorlevel 1 (
    echo Build failed.
    exit /b 1
)

echo.
echo Done. Exe is in dist\SquatReminder.exe
endlocal
