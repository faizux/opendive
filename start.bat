@echo off
cd /d "%~dp0"
rem No arguments: voice mode in the background, with the on-screen transcript and a tray icon (no console).
rem With arguments (e.g. --text, --inspect, "a command"): run in this console.
if "%~1"=="" (
  start "" ".venv\Scripts\pythonw.exe" run.py
  exit /b
)
call .venv\Scripts\activate.bat
python run.py %*
pause
