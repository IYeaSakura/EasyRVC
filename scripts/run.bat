@echo off
setlocal
cd /d "%~dp0.."
if exist ".venv\Scripts\python.exe" (
  set "PY=.venv\Scripts\python.exe"
) else (
  set "PY=C:\Users\Yae_S\.conda\envs\net_sakurain\python.exe"
)
echo EasyRVC -^> http://127.0.0.1:7860
start "" http://127.0.0.1:7860
"%PY%" -m uvicorn app.main:app --host 127.0.0.1 --port 7860
