@echo off
setlocal
title PolyStudio Local Web UI (http://127.0.0.1:8081)
set "PYTHONUTF8=1"
set "ROOT=%~dp0"
if exist "%ROOT%terminal\python\python.exe" (
    set "PY=%ROOT%terminal\python\python.exe"
) else (
    set "PY=%ROOT%terminal\.venv\Scripts\python.exe"
)
"%PY%" "%ROOT%chat_ui\chat_server.py" --port 8081 --upstream-port 8080 --open
if errorlevel 1 pause
