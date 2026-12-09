@echo off
rem Runs the application from source (developer machine).
setlocal
cd /d "%~dp0"
set UV_SYSTEM_CERTS=1
set PYTHONUTF8=1
uv run python main.py %*
