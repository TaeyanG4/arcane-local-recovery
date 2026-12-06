@echo off
cd /d "%~dp0"
if exist ".venv\Scripts\python.exe" (
  ".venv\Scripts\python.exe" -m arcane.update
  if errorlevel 1 goto end
  ".venv\Scripts\python.exe" -m arcane.launch_local
) else (
  python -m arcane.update
  if errorlevel 1 goto end
  python -m arcane.launch_local
)
:end
echo.
pause
