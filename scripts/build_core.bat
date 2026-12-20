@echo off
setlocal
cd /d "%~dp0.."
if not exist build mkdir build
where rustc >nul 2>&1 || (echo Rust 1.73+ with MSVC required & exit /b 1)
rustc --edition=2021 --crate-type cdylib -C opt-level=3 -C panic=abort native\peaks.rs -o build\infinilog_core.dll
exit /b %errorlevel%
