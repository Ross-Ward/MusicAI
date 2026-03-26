@echo off
:: MusicAI API Server Launcher
:: Run this FIRST before using the FL Studio Piano Roll script.
:: Loads the first available model automatically.

cd /d "%~dp0"
call venv\Scripts\activate.bat
echo.
echo =======================================================
echo  MusicAI API Server
echo  Listening on http://127.0.0.1:7861
echo  Keep this window open while using FL Studio!
echo =======================================================
echo.

:: Install FastAPI dependencies if not already installed
python -c "import fastapi" 2>nul || (
    echo Installing FastAPI and uvicorn...
    pip install fastapi uvicorn
)

python musicai_api.py
pause
