@echo off
chcp 65001 >nul
cd /d "%~dp0"
set PYTHONUTF8=1
if exist "training\intent_classifier\.venv\Scripts\python.exe" (
  "training\intent_classifier\.venv\Scripts\python.exe" -u scripts\share_site.py
) else if exist ".venv\Scripts\python.exe" (
  ".venv\Scripts\python.exe" -u scripts\share_site.py
) else (
  echo Python environment missing. Follow README.md to install requirements.
)
pause
