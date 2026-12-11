@echo off
rem Единая точка входа для Windows без проблем с ExecutionPolicy.
rem Примеры:
rem   run.cmd
rem   run.cmd -c config\variant1.json
rem   run.cmd -c config\variant1.json --only net,vlan
rem   run.cmd -c config\variant4.json --dry-run
setlocal
cd /d "%~dp0"
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0run.ps1" %*
exit /b %ERRORLEVEL%