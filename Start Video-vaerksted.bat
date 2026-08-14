@echo off
setlocal

set "PROJECT_DIR=%~dp0"
set "START_SCRIPT=%PROJECT_DIR%start_desktop.ps1"
set "PYTHON_EXE=%PROJECT_DIR%.venv\Scripts\python.exe"

if not exist "%START_SCRIPT%" (
    echo Startscriptet blev ikke fundet:
    echo %START_SCRIPT%
    echo.
    pause
    exit /b 1
)

if not exist "%PYTHON_EXE%" (
    echo Python-miljoet blev ikke fundet:
    echo %PYTHON_EXE%
    echo.
    pause
    exit /b 1
)

if /I "%~1"=="--check" (
    echo Batchfilen er klar.
    exit /b 0
)

start "Video-vaerksted" powershell.exe -NoProfile -ExecutionPolicy Bypass -WindowStyle Hidden -File "%START_SCRIPT%"
exit /b 0
