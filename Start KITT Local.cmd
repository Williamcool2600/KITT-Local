@echo off
setlocal
cd /d "%~dp0"
if not exist ".venv\Scripts\pythonw.exe" (
  echo KITT Local Python environment is missing.
  echo Recreate it with: py -3.12 -m venv .venv
  pause
  exit /b 1
)
start "KITT Local" ".venv\Scripts\pythonw.exe" "kitt_local.py"
endlocal
