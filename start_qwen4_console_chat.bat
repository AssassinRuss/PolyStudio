@echo off
setlocal
title PolyStudio Console Chat (http://127.0.0.1:8080)
set "PYTHONUTF8=1"
set "ROOT=%~dp0"
if exist "%ROOT%terminal\python\python.exe" (
    set "PY=%ROOT%terminal\python\python.exe"
) else (
    set "PY=%ROOT%terminal\.venv\Scripts\python.exe"
)
"%PY%" "%ROOT%terminal\tools\chat.py" --port 8080 --max-tokens 32768
pause
