@echo off
cd /d "%~dp0"
if not exist ".venv\Scripts\python.exe" (
  echo Run uv sync --locked in this repository first.
  pause
  exit /b 1
)
if not exist ".ppma\user-experience-demo\settings.json" (
  ".venv\Scripts\python.exe" -m scripts.bridge_demo setup
  if errorlevel 1 (
    pause
    exit /b 1
  )
)
".venv\Scripts\python.exe" -m scripts.bridge_demo start
if errorlevel 1 pause
