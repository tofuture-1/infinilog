@echo off
setlocal
chcp 65001 >nul
set "PYTHONIOENCODING=utf-8"
cd /d "%~dp0.."

call "%~dp0find_python.bat"
if errorlevel 1 goto :fail

set "PYTHONPATH=%CD%\.buildtools;%CD%\.deps"
"%PY%" -c "import numpy, serial, pyqtgraph, PySide6" >nul 2>&1
if errorlevel 1 (
    echo [INFINILOG] Dependencies missing, running bootstrap_deps.py ...
    "%PY%" "%~dp0bootstrap_deps.py"
    if errorlevel 1 goto :fail
)

"%PY%" -m PyInstaller --version >nul 2>&1
if errorlevel 1 (
    echo [INFINILOG] installing PyInstaller into .buildtools ...
    "%PY%" -m pip install --disable-pip-version-check --target .buildtools pyinstaller
    if errorlevel 1 goto :fail
)

echo [INFINILOG] building one-folder portable app ...
"%PY%" -m PyInstaller --noconfirm --clean --windowed --name INFINILOG ^
  --paths "%CD%\.deps" ^
  --exclude-module torch ^
  --collect-submodules serial ^
  --hidden-import serial.tools.list_ports ^
  --icon "%CD%\assets\INFINILOG.ico" ^
  --add-data "%CD%\assets\INFINILOG.ico;." ^
  --add-data "%CD%\themes;themes" ^
  --distpath "%CD%\dist" --workpath "%CD%\build" --specpath "%CD%\build" ^
  "%CD%\infinilog.py"
if errorlevel 1 goto :fail

copy /Y "examples\demo_config.json" "dist\INFINILOG\" >nul
if errorlevel 1 goto :fail
copy /Y "README.md" "dist\INFINILOG\" >nul
if errorlevel 1 goto :fail

echo [INFINILOG] creating portable zip ...
"%PY%" -m zipfile -c "dist\INFINILOG-portable.zip" "dist\INFINILOG"
if errorlevel 1 goto :fail

echo.
echo Done:
echo   dist\INFINILOG\INFINILOG.exe
echo   dist\INFINILOG-portable.zip
pause
exit /b 0

:fail
echo.
echo Build failed. Check the message above.
pause
exit /b 1
