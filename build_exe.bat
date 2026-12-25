@echo off
chcp 65001 >nul
cd /d "%~dp0"

if not exist ".venv\Scripts\python.exe" (
    echo [!] Virtual environment .venv not found. Creating and installing dependencies...
    python -m venv .venv
    ".venv\Scripts\python.exe" -m pip install -r requirements.txt pyinstaller
)

echo [*] Building standalone SmartDownloadManager.exe ...
".venv\Scripts\python.exe" -m PyInstaller ^
    --noconfirm ^
    --clean ^
    --onefile ^
    --windowed ^
    --name "SmartDownloadManager" ^
    --icon "ui\assets\app.ico" ^
    --add-data "ui\assets;ui\assets" ^
    --add-data "browser_extension;browser_extension" ^
    --collect-all customtkinter ^
    --collect-data imageio_ffmpeg ^
    main.py

if exist "dist\SmartDownloadManager.exe" (
    echo.
    echo [OK] Build complete: dist\SmartDownloadManager.exe
) else (
    echo.
    echo [ERROR] Build failed.
    exit /b 1
)
