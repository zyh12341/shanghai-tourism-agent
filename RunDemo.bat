@echo off
setlocal
cd /d "%~dp0"
if not exist .venv\Scripts\python.exe (
  python -m venv .venv || goto failed
)
.venv\Scripts\python.exe -c "import fastapi,uvicorn,httpx,dotenv,numpy,pydantic" 2>nul
if errorlevel 1 (
  .venv\Scripts\python.exe -m pip install -r requirements.txt || goto failed
)
set APP_MODE=demo
echo Open http://127.0.0.1:8010/ in your browser after startup.
.venv\Scripts\python.exe -m uvicorn main:app --host 127.0.0.1 --port 8010
if not errorlevel 1 exit /b 0
:failed
echo Check Python 3.11, your internet connection and port 8010.
pause
exit /b 1
