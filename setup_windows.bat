@echo off
setlocal
cd /d "%~dp0"
echo === Kanak Products Enricher setup ===
where py >nul 2>nul
if errorlevel 1 (
  echo Python launcher ^(py^) was not found. Install Python 3.11 or newer from https://www.python.org/downloads/windows/ and tick "Add Python to PATH".
  pause
  exit /b 1
)
if not exist .venv (
  py -3.11 -m venv .venv
  if errorlevel 1 py -3 -m venv .venv
  if errorlevel 1 (
    echo Could not create the virtual environment. Check your Python installation.
    pause
    exit /b 1
  )
)
.venv\Scripts\python.exe -m pip install --upgrade pip
.venv\Scripts\python.exe -m pip install -r requirements.txt
if errorlevel 1 (
  echo Dependency installation failed. Check your internet connection and try again.
  pause
  exit /b 1
)
if not exist .env copy .env.example .env >nul
echo.
echo Setup complete. To inspect Telegram first, edit only TELEGRAM_API_ID and TELEGRAM_API_HASH in .env.
echo Then follow README_SCAN_FIRST.md or run inspect_telegram_windows.bat.
echo Shopify credentials are not needed for this diagnostic scanner.
notepad .env
pause
