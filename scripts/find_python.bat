@echo off
set "PY="
if defined INFINILOG_PYTHON (
    call :try_python "%INFINILOG_PYTHON%"
    if not defined PY goto :missing
    exit /b 0
)
call :try_python "%LOCALAPPDATA%\Programs\Python\Python313\python.exe"
if defined PY exit /b 0
for /f "delims=" %%P in ('where.exe python.exe 2^>nul') do (
    call :try_python "%%P"
    if defined PY exit /b 0
)
for /f "delims=" %%P in ('py -3.13 -c "import sys; print(sys.executable)" 2^>nul') do (
    call :try_python "%%P"
    if defined PY exit /b 0
)

:missing
echo [INFINILOG] Python 3.13 x64 was not found. Set INFINILOG_PYTHON to its python.exe path.
exit /b 1

:try_python
if not exist "%~1" exit /b 1
if /i "%~dp1"=="%LOCALAPPDATA%\Microsoft\WindowsApps\" exit /b 1
"%~1" -c "import struct,sys; sys.exit(not (sys.version_info[:2] == (3, 13) and struct.calcsize('P') == 8))" >nul 2>&1
if errorlevel 1 exit /b 1
set "PY=%~1"
exit /b 0
