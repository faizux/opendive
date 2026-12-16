@echo off
cd /d "%~dp0"
echo === opendive setup ===
where python >nul 2>nul || (echo Python not found. Install Python 3.11 or 3.12 from python.org and tick "Add to PATH". & pause & exit /b 1)
where ollama >nul 2>nul || (echo Ollama not found. Install it from https://ollama.com/download & pause & exit /b 1)

python -m venv .venv
call .venv\Scripts\activate.bat
python -m pip install --upgrade pip
pip install -r requirements.txt || (echo pip install failed & pause & exit /b 1)

echo.
echo === Downloading the vision model (about 3.7 GB) ===
ollama pull ahmadwaqar/holo-3.1:4b-q4

echo.
echo Setup done. Run start.bat to begin.
pause
