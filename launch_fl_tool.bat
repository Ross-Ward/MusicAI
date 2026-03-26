@echo off
:: RC Stable Audio Tools - FL Studio External Tool Launcher
:: Place this .bat file path in FL Studio > Options > External Tools

cd /d "%~dp0"
call venv\Scripts\activate.bat
echo.
echo =======================================================
echo  RC Stable Audio Tools - AI Music Generator
echo  Launched from FL Studio External Tools
echo =======================================================
echo.
python run_gradio.py
pause
