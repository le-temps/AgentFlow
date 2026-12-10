@echo off
setlocal
cd /d "%~dp0"

REM Node.js: use the DSH runtime if present, otherwise "node" on PATH.
set "NODE_CMD=node"
if exist "C:\Users\29855\.dsh\dsh-runtimes\dsh-primary-runtime\dependencies\node\bin\node.exe" set "NODE_CMD=C:\Users\29855\.dsh\dsh-runtimes\dsh-primary-runtime\dependencies\node\bin\node.exe"

REM Python: the project venv.
set "PY_CMD=%~dp0.venv\Scripts\python.exe"
if not exist "%PY_CMD%" set "PY_CMD=python"

REM esbuild writes to the OS temp dir; point it at the workspace to avoid ACL errors.
if not exist ".build-tmp" mkdir ".build-tmp"
set "TEMP=%~dp0.build-tmp"
set "TMP=%~dp0.build-tmp"
set "PYTHONPATH=%~dp0backend\src"

echo [1/3] Building frontend...
pushd frontend
call %NODE_CMD% node_modules\typescript\bin\tsc --noEmit
if errorlevel 1 goto fail_frontend
call %NODE_CMD% node_modules\vite\bin\vite.js build
if errorlevel 1 goto fail_frontend
popd

echo [2/3] Starting Feishu bot (background)...
start /b "" cmd /c "%PY_CMD% -m agentflow.adapters.feishu >> feishu-bot.out 2>&1"

echo [3/3] Launching desktop shell (backend auto-starts)...
pushd desktop
call %NODE_CMD% launch.cjs
popd

goto end

:fail_frontend
popd
echo Frontend build failed. Check the error above.
pause
exit /b 1

:end
endlocal
