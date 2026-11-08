@echo off
cd /d "%~dp0"
if exist ".venv\Scripts\python.exe" (
  ".venv\Scripts\python.exe" -m arcane.launch_local
) else (
  python -m arcane.launch_local
)
echo.
pause
