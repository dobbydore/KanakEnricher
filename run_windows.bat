@echo off
setlocal
cd /d "%~dp0"
if not exist .venv\Scripts\python.exe (
  echo Run setup_windows.bat first.
  pause
  exit /b 1
)
if not exist .env (
  copy .env.example .env >nul
  echo Created .env. Edit it, then run this file again.
  notepad .env
  pause
  exit /b 0
)
.venv\Scripts\python.exe main.py
pause
