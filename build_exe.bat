@echo off
cd /d "%~dp0"
echo Installing pypresence, pystray, Pillow, and PyInstaller...
python -m pip install -r requirements.txt pyinstaller
if errorlevel 1 (
    echo.
    echo Failed to install build tools. Make sure Python 3.10+ is installed and added to PATH.
    pause
    exit /b 1
)
echo Building standalone FH6DiscordRPC.exe...
python -m PyInstaller --noconfirm --onefile --windowed --icon "fh6_icon.ico" --add-data "cars.json;." --add-data "fh6_icon.ico;." --name FH6DiscordRPC gui_app.py
if errorlevel 1 (
    echo.
    echo Build failed.
    pause
    exit /b 1
)
copy /y "cars.json" "dist\cars.json" >nul
copy /y "zones.json" "dist\zones.json" >nul
echo.
echo Done! Your standalone app is ready at: dist\FH6DiscordRPC.exe
echo You can copy FH6DiscordRPC.exe anywhere and run it without Python installed.
pause
