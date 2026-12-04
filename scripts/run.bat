@echo off
rem Thin wrapper: pick an interpreter, then hand over to ..\main.py.
setlocal
cd /d "%~dp0.."
if exist ".venv\Scripts\python.exe" (
  set "PY=.venv\Scripts\python.exe"
) else (
  set "PY=python"
)
"%PY%" main.py --open %*
