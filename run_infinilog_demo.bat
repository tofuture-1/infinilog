@echo off
setlocal
chcp 65001 >nul
set "PYTHONIOENCODING=utf-8"
cd /d "%~dp0"

set "PY=python"
if exist "%LOCALAPPDATA%\Programs\Python\Python313\python.exe" set "PY=%LOCALAPPDATA%\Programs\Python\Python313\python.exe"

if not exist ".deps\PySide6" (
    echo [INFINILOG] .deps not found, running bootstrap_deps.py ...
    "%PY%" bootstrap_deps.py
    if errorlevel 1 (
        echo.
        echo Dependency setup failed.
        pause
        exit /b 1
    )
)

"%PY%" infinilog.py --config demo_config.json --demo %*
if errorlevel 1 pause
