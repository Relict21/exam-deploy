@echo off
rem Публикация проекта на GitHub — работает из путей с пробелами (Telegram Desktop и т.п.)
rem   publish.cmd                                   # приватный репозиторий с именем папки
rem   publish.cmd -Repo user/exam-deploy -Public
rem   publish.cmd -Repo Relict21/exam-deploy
setlocal
cd /d "%~dp0"
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0publish.ps1" %*
exit /b %ERRORLEVEL%