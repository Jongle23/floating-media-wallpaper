@echo off
REM Builds FloatingWallpaper.exe from main.py using PyInstaller.
REM Run this from inside the "Floating Media Wallpaper" folder.
REM Uses Python 3.13, or 3.12 if that isn't installed.

REM If a previous build's exe is still running, PyInstaller can't
REM overwrite it ("Access is denied" / WinError 5). Close it first —
REM this is harmless even if it's not running (taskkill just reports
REM "not found" and the build continues either way).
echo Closing any running FloatingWallpaper.exe first...
taskkill /IM FloatingWallpaper.exe /F >nul 2>&1
timeout /t 1 /nobreak >nul

set PYVER=3.13
py -3.13 --version >nul 2>&1 || set PYVER=3.12

py -%PYVER% -m pip install -r requirements.txt pyinstaller

py -%PYVER% -m PyInstaller --noconfirm --onefile --windowed ^
    --name "FloatingWallpaper" ^
    --icon "icon.ico" ^
    --collect-all cv2 ^
    --collect-all soundcard ^
    --collect-all psutil ^
    main.py

echo.
echo Done. Your exe is in the "dist" folder: dist\FloatingWallpaper.exe
echo Copy that exe (config.txt will be created next to it) to wherever you want it to live.
pause
