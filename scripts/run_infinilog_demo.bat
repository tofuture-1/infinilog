@echo off
setlocal
cd /d "%~dp0.."
if not exist ".local\demo_config.json" (
    if not exist ".local" mkdir ".local"
    copy /Y "examples\demo_config.json" ".local\demo_config.json" >nul
    if errorlevel 1 exit /b 1
)
call "%~dp0run_infinilog.bat" --config .local\demo_config.json --demo %*
exit /b %errorlevel%
