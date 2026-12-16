@echo off
cd /d "%~dp0"
rem Voice mode with the transcript overlay AND this console showing the full log.
call .venv\Scripts\activate.bat
python run.py %*
pause
