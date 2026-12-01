@echo off
setlocal
cd /d "%~dp0"
if not exist ".venv\Scripts\python.exe" (
  echo LineViewer virtual environment was not found at .venv.
  pause
  exit /b 1
)
".venv\Scripts\python.exe" -m lineviewer
if errorlevel 1 pause
