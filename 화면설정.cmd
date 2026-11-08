@echo off
cd /d "%~dp0"
if exist ".venv\Scripts\python.exe" (
  ".venv\Scripts\python.exe" -m arcane.display_settings
) else (
  python -m arcane.display_settings
)
if errorlevel 1 pause
