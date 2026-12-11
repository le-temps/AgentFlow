@echo off
setlocal
cd /d "%~dp0"

REM 关闭已有的 electron 与 python（不碰 DSH 的 pythonw.exe）
taskkill /f /im electron.exe >nul 2>&1
taskkill /f /im python.exe >nul 2>&1
timeout /t 2 /nobreak >nul

set "NODE_CMD=node"
if exist "C:\Users\29855\.dsh\dsh-runtimes\dsh-primary-runtime\dependencies\node\bin\node.exe" set "NODE_CMD=C:\Users\29855\.dsh\dsh-runtimes\dsh-primary-runtime\dependencies\node\bin\node.exe"
set "PY_CMD=%~dp0.venv\Scripts\python.exe"
if not exist "%PY_CMD%" set "PY_CMD=python"
if not exist ".build-tmp" mkdir ".build-tmp"
set "TEMP=%~dp0.build-tmp"
set "TMP=%~dp0.build-tmp"
set "PYTHONPATH=%~dp0backend\src"

echo [1/2] 启动飞书 bot（后台）...
start /b "" cmd /c "%PY_CMD% -m agentflow.adapters.feishu >> feishu-bot.out 2>&1"

echo [2/2] 启动桌面壳（后端自动拉起）...
pushd desktop
call %NODE_CMD% launch.cjs
popd

endlocal
