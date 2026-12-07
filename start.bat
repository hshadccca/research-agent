@echo off
cd /d "%~dp0"
title Research Agent
if not exist ".venv\Scripts\python.exe" (
  echo [1/2] Creating Python environment...
  python -m venv .venv || goto :fail
)
fc /b requirements.txt ".venv\requirements.installed" >nul 2>&1
if errorlevel 1 (
  echo [2/2] Installing dependencies...
  ".venv\Scripts\python.exe" -m pip install -q -r requirements.txt -i https://mirrors.aliyun.com/pypi/simple/ || goto :fail
  copy /y requirements.txt ".venv\requirements.installed" >nul
)
".venv\Scripts\python.exe" -X utf8 app.py
pause
exit /b
:fail
echo Setup failed. Make sure Python 3.10+ is installed and on PATH.
pause
