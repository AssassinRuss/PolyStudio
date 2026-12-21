@echo off
setlocal
title PolyStudio - Qwen4-35B-A3B [3D Blender MCP Mode, http://127.0.0.1:8080]
set "PYTHONUTF8=1"
set "ROOT=%~dp0"
if exist "%ROOT%terminal\python\python.exe" (
    set "PY=%ROOT%terminal\python\python.exe"
) else (
    set "PY=%ROOT%terminal\.venv\Scripts\python.exe"
)
cd /d "%ROOT%terminal"
"%PY%" "%ROOT%terminal\serve\server.py" --engine strata --config "%ROOT%terminal\strata-qwen4-blender3d.json" --port 8080 --open
if errorlevel 1 pause
