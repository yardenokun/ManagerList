@echo off
rem Builds the standalone Windows exe dist\Manager-ist.exe (no Python, no SQL software needed to run it) and the same
rem program as a folder, zipped: dist\Manager-ist.zip (starts 4x faster, and is not blocked as a self-extracting exe).
rem   build.bat          full: tests, build, bundle audit, self-test of the exe and of the unzipped folder
rem   build.bat fast     skip the unit tests
setlocal
cd /d "%~dp0"
set UV_SYSTEM_CERTS=1
set PYTHONUTF8=1

where uv >nul 2>nul
if errorlevel 1 (
  echo ERROR: "uv" was not found. Install it from https://docs.astral.sh/uv/ ^(developer machine only^).
  exit /b 1
)

uv sync --frozen
if errorlevel 1 exit /b 1

if /i not "%~1"=="fast" (
  uv run pytest -q
  if errorlevel 1 (echo ERROR: tests failed - not building. & exit /b 1)
)

if exist dist\Manager-ist.exe del /q dist\Manager-ist.exe
if exist dist\Manager-ist rd /s /q dist\Manager-ist
uv run pyinstaller packaging\Manager-ist.spec --noconfirm --clean --distpath dist --workpath build\pyinstaller
if errorlevel 1 (echo ERROR: PyInstaller failed. & exit /b 1)

uv run python packaging\build_check.py
if errorlevel 1 (echo ERROR: bundle audit failed. & exit /b 1)

if exist dist\selftest.txt del dist\selftest.txt
start /wait "" dist\Manager-ist.exe --self-test --self-test-out dist\selftest.txt
set RC=%ERRORLEVEL%
if exist dist\selftest.txt type dist\selftest.txt
if not "%RC%"=="0" (echo ERROR: EXE self-test failed with exit code %RC%. & exit /b %RC%)

rem The folder form the way a user gets it: unzipped into a new folder, then run from there
if exist build\zip-check rd /s /q build\zip-check
uv run python -m zipfile -e dist\Manager-ist.zip build\zip-check
if errorlevel 1 (echo ERROR: dist\Manager-ist.zip could not be unzipped. & exit /b 1)
if exist dist\selftest-folder.txt del dist\selftest-folder.txt
start /wait "" build\zip-check\Manager-ist\Manager-ist.exe --self-test --self-test-out dist\selftest-folder.txt
set RC=%ERRORLEVEL%
if exist dist\selftest-folder.txt type dist\selftest-folder.txt
if not "%RC%"=="0" (echo ERROR: self-test of the unzipped folder failed with exit code %RC%. & exit /b %RC%)

echo.
echo OK: dist\Manager-ist.exe  ^(one file; copy it to another PC, no installation needed^)
echo OK: dist\Manager-ist.zip  ^(the same program as a folder: unzip, run Manager-ist\Manager-ist.exe^)
exit /b 0
