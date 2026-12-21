@echo off
setlocal
set "PYTHONUTF8=1"
set "ROOT=%~dp0"
if exist "%ROOT%terminal\python\pythonw.exe" (
    start "" "%ROOT%terminal\python\pythonw.exe" "%ROOT%chat_ui\polystrata_app.py" --port 8080
) else if exist "%ROOT%terminal\python\python.exe" (
    start "" "%ROOT%terminal\python\python.exe" "%ROOT%chat_ui\polystrata_app.py" --port 8080
) else if exist "%ROOT%terminal\.venv\Scripts\pythonw.exe" (
    start "" "%ROOT%terminal\.venv\Scripts\pythonw.exe" "%ROOT%chat_ui\polystrata_app.py" --port 8080
) else (
    start "" "%ROOT%terminal\.venv\Scripts\python.exe" "%ROOT%chat_ui\polystrata_app.py" --port 8080
)
