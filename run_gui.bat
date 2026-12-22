@echo off
cd /d "%~dp0"
echo Checking Python dependencies...
python -m pip install -q -r requirements.txt
if errorlevel 1 (
    echo.
    echo Could not install dependencies. Make sure Python 3.10+ is installed and added to PATH.
    pause
    exit /b 1
)
start "" pythonw gui_app.py
if errorlevel 1 (
    python gui_app.py
    pause
)
