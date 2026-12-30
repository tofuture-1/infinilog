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

call "%~dp0build_core.bat" release
if errorlevel 1 goto :fail
set "PORTABLE_DIR=portable"
if "%INFINILOG_ALT_BUILD%"=="1" set "PORTABLE_DIR=portable-next"
echo [INFINILOG] building one-folder portable app ...
set "VERSION="
for /f "delims=" %%V in ('call "%PY%" "%~dp0release_package.py" --version') do set "VERSION=%%V"
if not defined VERSION goto :fail
"%PY%" -m PyInstaller --noconfirm --clean --windowed --name INFINILOG ^
  --paths "%CD%\.deps" ^
  --exclude-module PySide6.QtQuick ^
  --exclude-module PySide6.QtQml ^
  --exclude-module PySide6.QtPdf ^
  --hidden-import PySide6.QtOpenGL ^
  --hidden-import PySide6.QtOpenGLWidgets ^
  --exclude-module torch ^
  --exclude-module scipy ^
  --exclude-module matplotlib ^
  --exclude-module PIL ^
  --collect-submodules serial ^
  --hidden-import serial.tools.list_ports ^
  --icon "%CD%\assets\INFINILOG.ico" ^
  --add-data "%CD%\assets\INFINILOG.ico;." ^
  --add-data "%CD%\themes;themes" ^
  --add-data "%CD%\extensions\catalog-v2.json;extensions" ^
  --add-data "%CD%\extensions\speed-dial.json;extensions" ^
  --add-data "%CD%\extensions\dm-feedback.json;extensions" ^
  --add-data "%CD%\extensions\midnight.json;extensions" ^
  --add-data "%CD%\app\ai\ai_stdio.py;app/ai" ^
  --add-data "%CD%\examples\dm_feedback.json;examples" ^
  --add-data "%CD%\examples\dji_speed.json;examples" ^
  --add-data "%CD%\version.txt;." ^
  --add-data "%CD%\docs\release-notes.json;docs" ^
  --add-binary "%CD%\build\release-core\infinilog_core.dll;." ^
  --add-data "%~dp0apply_update.ps1;." ^
  --distpath "%CD%\build\%PORTABLE_DIR%" --workpath "%CD%\build" --specpath "%CD%\build" ^
  "%CD%\infinilog.py"
if errorlevel 1 goto :fail

copy /Y "examples\demo_config.json" "build\%PORTABLE_DIR%\INFINILOG\" >nul
if errorlevel 1 goto :fail
copy /Y "README.md" "build\%PORTABLE_DIR%\INFINILOG\" >nul
copy /Y "UPDATE.md" "build\%PORTABLE_DIR%\INFINILOG\" >nul
if errorlevel 1 goto :fail
mkdir "build\%PORTABLE_DIR%\INFINILOG\docs"
copy /Y "docs\RELEASING.md" "build\%PORTABLE_DIR%\INFINILOG\docs\" >nul
if errorlevel 1 goto :fail

mkdir "build\%PORTABLE_DIR%\INFINILOG\docs\images"
mkdir "build\%PORTABLE_DIR%\INFINILOG\examples"
for %%F in (docs\ROADMAP.md docs\MANUAL.md docs\images\can-summary.png examples\dm_feedback.json examples\dji_speed.json examples\example-percent.ilog examples\build_meter.py) do (
  copy /Y "%%F" "build\%PORTABLE_DIR%\INFINILOG\%%F" >nul
  if errorlevel 1 goto :fail
)
echo [INFINILOG] bundling the DM CAN runtime ...
"%PY%" -c "from app.can.dm_can_native import install_runtime; from pathlib import Path; p=Path('.local/can'); (p/'dm_device.dll').is_file() and (p/'libusb-1.0.dll').is_file() or install_runtime('.')"
if errorlevel 1 goto :fail
mkdir "build\%PORTABLE_DIR%\INFINILOG\.local\can"
copy /Y ".local\can\dm_device.dll" "build\%PORTABLE_DIR%\INFINILOG\.local\can\" >nul
if errorlevel 1 goto :fail
copy /Y ".local\can\libusb-1.0.dll" "build\%PORTABLE_DIR%\INFINILOG\.local\can\" >nul
if errorlevel 1 goto :fail

echo [INFINILOG] creating portable zip ...
"%PY%" "%~dp0release_package.py" "build\%PORTABLE_DIR%\INFINILOG" "dist"
if errorlevel 1 goto :fail

echo.
echo Done:
echo   GitHub Release tag: v%VERSION%
echo   Upload: "%CD%\dist\INFINILOG-portable.zip"
echo   Local ZIP updates: keep INFINILOG-portable.zip.sha256 next to the ZIP.
pause
exit /b 0

:fail
echo.
echo Build failed. Check the message above.
pause
exit /b 1
