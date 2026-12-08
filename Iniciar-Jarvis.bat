@echo off
setlocal
cd /d "%~dp0"

if not exist "ui\node_modules" (
  pushd ui
  call npm install
  if errorlevel 1 goto :fail
  popd
)

if not exist "ui\dist\index.html" (
  pushd ui
  call npm run build
  if errorlevel 1 goto :fail
  popd
)

start "Jarvis local" /b py -3.11 -m control_os.web_api --host 127.0.0.1 --port 4318
timeout /t 2 /nobreak >nul
start "" "http://127.0.0.1:4318/"
echo Jarvis disponivel em http://127.0.0.1:4318/
exit /b 0

:fail
echo Falha ao preparar a interface Jarvis.
exit /b 1
