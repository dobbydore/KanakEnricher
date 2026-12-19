@echo off
setlocal
cd /d "%~dp0"
echo === Kanak Enricher: Telegram diagnostic inspection ===
echo This only reads Telegram messages and reports media metadata. It does NOT access Shopify.
if not exist ".venv\Scripts\python.exe" (
  echo Python environment not found. Run setup_windows.bat first.
  pause
  exit /b 1
)
if not exist ".env" (
  echo .env not found. Run setup_windows.bat first, then add Telegram API credentials.
  pause
  exit /b 1
)
echo.
echo Default scan: latest 500 messages; no media binaries downloaded.
echo To download a small local sample, run from Command Prompt:
echo .venv\Scripts\python.exe main.py telegram-inspect --limit 500 --download-sample 10
echo.
.venv\Scripts\python.exe main.py telegram-inspect --limit 500
if errorlevel 1 (
  echo.
  echo Inspection did not finish. Read the error above, then retry after fixing the setting.
)
echo.
pause
