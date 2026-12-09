@echo off
rem Builds the standalone Windows folder dist\ResearchManager\ResearchManager.exe (no Python/SQL needed to run it).
rem   build.bat          full: tests, build, bundle audit, EXE self-test
rem   build.bat fast     skip the unit tests
setlocal
cd /d "%~dp0"
set UV_SYSTEM_CERTS=1
set PYTHONUTF8=1

where uv >nul 2>nul
if errorlevel 1 (
  echo ERROR: "uv" was not found. Install it from https://docs.astral.sh/uv/ ^(one-time, developer machine only^).
  exit /b 1
)

uv sync --frozen
if errorlevel 1 exit /b 1

if /i not "%~1"=="fast" (
  uv run pytest -q
  if errorlevel 1 (echo ERROR: tests failed - not building. & exit /b 1)
)

if exist dist\ResearchManager rmdir /s /q dist\ResearchManager
uv run pyinstaller packaging\ResearchManager.spec --noconfirm --clean --distpath dist --workpath build\pyinstaller
if errorlevel 1 (echo ERROR: PyInstaller failed. & exit /b 1)

uv run python packaging\build_check.py dist\ResearchManager
if errorlevel 1 (echo ERROR: bundle audit failed. & exit /b 1)

if exist dist\selftest.txt del dist\selftest.txt
start /wait "" dist\ResearchManager\ResearchManager.exe --self-test --self-test-out dist\selftest.txt
set RC=%ERRORLEVEL%
if exist dist\selftest.txt type dist\selftest.txt
if not "%RC%"=="0" (echo ERROR: EXE self-test failed with exit code %RC%. & exit /b %RC%)

echo.
echo OK: dist\ResearchManager\ResearchManager.exe  ^(copy the whole folder to another PC; no installation needed^)
exit /b 0
