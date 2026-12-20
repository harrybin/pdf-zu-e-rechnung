@echo off
setlocal
cd /d "%~dp0"

where.exe uv >nul 2>&1
if errorlevel 1 (
    echo uv wurde nicht gefunden. Bitte installieren und zum PATH hinzufuegen.
    pause
    exit /b 1
)

uv run --locked --python 3.13 -m e_rechnung.qt_desktop
set "APP_EXIT_CODE=%ERRORLEVEL%"
if not "%APP_EXIT_CODE%"=="0" pause
exit /b %APP_EXIT_CODE%
