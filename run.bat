@echo off
cd /d "%~dp0"
conda run -p "F:\conda-envs\stable-audio" --no-capture-output python run_gradio.py
pause
