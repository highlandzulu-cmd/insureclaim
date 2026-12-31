@echo off
rem Double-click to start InsureClaim. Needs Docker Desktop.
cd /d "%~dp0"
title InsureClaim

where docker >nul 2>nul
if errorlevel 1 (
  echo Docker Desktop is not installed.
  echo Get it from https://www.docker.com/products/docker-desktop/ then double-click this file again.
  goto end
)
docker info >nul 2>nul
if not errorlevel 1 goto dockerready
echo Starting Docker Desktop...
start "" "%ProgramFiles%\Docker\Docker\Docker Desktop.exe"
set /a tries=0
:waitdocker
ping -n 4 127.0.0.1 >nul
docker info >nul 2>nul
if not errorlevel 1 goto dockerready
set /a tries+=1
if %tries% lss 40 goto waitdocker
echo Docker is not ready. Open Docker Desktop, finish its setup, then try again.
goto end

:dockerready
where ollama >nul 2>nul
if errorlevel 1 (
  echo Ollama is not installed: everything works, but the Ask page shows policy clauses instead of written answers.
  goto startapp
)
ollama list 2>nul | findstr /c:"llama3.2:3b" >nul
if errorlevel 1 (
  echo Downloading the AI model, 2 GB, first time only...
  ollama pull llama3.2:3b
)

:startapp
echo Starting InsureClaim. The first time takes several minutes; after that, seconds.
docker compose up -d --build
if errorlevel 1 (
  echo Could not start. Send a photo of this window to the team.
  goto end
)
set /a tries=0
:waitapp
curl.exe -fs -o nul http://127.0.0.1:5050/login
if not errorlevel 1 goto ready
set /a tries+=1
if %tries% geq 60 (
  echo It did not start in time. Last messages:
  docker compose logs --tail 20
  goto end
)
ping -n 4 127.0.0.1 >nul
goto waitapp

:ready
echo.
echo InsureClaim is ready: http://127.0.0.1:5050
start "" http://127.0.0.1:5050

:end
echo.
pause
