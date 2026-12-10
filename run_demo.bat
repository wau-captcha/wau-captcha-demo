@echo off
setlocal
cd /d "%~dp0"

if not exist ".venv\Scripts\python.exe" (
    echo [1/2] Creating virtual environment (.venv)...
    python -m venv .venv
    .venv\Scripts\python.exe -m pip install --upgrade pip
    .venv\Scripts\pip.exe install -r requirements.txt
)

if "%DEMO_HOST%"=="" set DEMO_HOST=127.0.0.1
if "%DEMO_PORT%"=="" set DEMO_PORT=8085

echo [2/2] Starting demo at http://%DEMO_HOST%:%DEMO_PORT%
start "" "http://%DEMO_HOST%:%DEMO_PORT%"
.venv\Scripts\python.exe app.py
