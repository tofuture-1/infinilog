@echo off
setlocal
chcp 65001 >nul
set "PYTHONIOENCODING=utf-8"
cd /d "%~dp0.."

call "%~dp0find_python.bat"
if errorlevel 1 (
    pause
    exit /b 1
)

"%PY%" -c "import sys; sys.path.insert(0, '.deps'); import numpy, serial, pyqtgraph, PySide6" >nul 2>&1
if errorlevel 1 (
    echo [INFINILOG] Dependencies missing, running bootstrap_deps.py ...
    "%PY%" "%~dp0bootstrap_deps.py"
    if errorlevel 1 (
        echo.
        echo Dependency setup failed.
        pause
        exit /b 1
    )
)

"%PY%" infinilog.py %*
if errorlevel 1 pause
