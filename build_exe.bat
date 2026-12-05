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
    if errorlevel 1 goto :fail
)

if not exist ".buildtools\PyInstaller" (
    echo [INFINILOG] installing PyInstaller into .buildtools ...
    "%PY%" -m pip install --disable-pip-version-check --target .buildtools pyinstaller
    if errorlevel 1 goto :fail
)

set "PYTHONPATH=%CD%\.buildtools;%CD%\.deps"
echo [INFINILOG] building one-folder portable app ...
"%PY%" -m PyInstaller --noconfirm --clean --windowed --name INFINILOG ^
  --paths "%CD%\.deps" ^
  --collect-all pyqtgraph ^
  --collect-submodules serial ^
  --hidden-import serial.tools.list_ports ^
  --icon "%CD%\INFINILOG.ico" ^
  --add-data "%CD%\INFINILOG.ico;." ^
  --add-data "%CD%\demo_config.json;." ^
  --add-data "%CD%\README.md;." ^
  --distpath "%CD%\dist" --workpath "%CD%\build" --specpath "%CD%\build" ^
  "%CD%\infinilog.py"
if errorlevel 1 goto :fail

copy /Y "demo_config.json" "dist\INFINILOG\" >nul
copy /Y "README.md" "dist\INFINILOG\" >nul
copy /Y "INFINILOG.ico" "dist\INFINILOG\" >nul

echo [INFINILOG] creating portable zip ...
powershell -NoProfile -Command ^
  "Compress-Archive -Path 'dist\INFINILOG' -DestinationPath 'dist\INFINILOG-portable.zip' -Force"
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
