@echo off
setlocal
cd /d "%~dp0.."
set "CORE_DIR=build"
if "%~1"=="release" set "CORE_DIR=build\release-core"
if not exist "%CORE_DIR%" mkdir "%CORE_DIR%"
where rustc >nul 2>&1 || (echo Rust 1.73+ with MSVC required & exit /b 1)
rustc --edition=2021 --crate-type cdylib -C opt-level=3 -C panic=abort native\peaks.rs -o "%CORE_DIR%\infinilog_core.dll"
exit /b %errorlevel%
