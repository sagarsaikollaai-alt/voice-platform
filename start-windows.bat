@echo off
setlocal
cd /d "%~dp0"

if not exist ".venv\Scripts\python.exe" (
  echo Setting up. This happens once and can take a few minutes.
  py -3 -m venv .venv 2>nul || python -m venv .venv
)
if not exist ".venv\Scripts\python.exe" (
  echo Python was not found. Install Python 3.13 from python.org, tick
  echo "Add python.exe to PATH", then double-click this file again.
  goto stop
)
fc /b requirements.txt ".venv\installed.txt" >nul 2>nul || (
  ".venv\Scripts\python.exe" -m pip install -r requirements.txt || goto failed
  copy /y requirements.txt ".venv\installed.txt" >nul
)
if not exist ".env" (
  copy ".env.example" ".env" >nul
  echo Notepad is opening. Paste your keys, save, then close Notepad.
  notepad ".env"
)
start "" /b cmd /c "timeout /t 6 /nobreak >nul & start http://localhost:8000"
echo Keep this window open while you use the platform. Press Ctrl+C to stop.
".venv\Scripts\python.exe" run.py
goto stop

:failed
echo Setup failed. Copy the red text above into the chat.
:stop
pause
