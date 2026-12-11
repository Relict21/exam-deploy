#boot.ps1 — однострочник для Windows: скачать проект с GitHub и запустить мастер.
# Использование (в PowerShell):
#   irm https://raw.githubusercontent.com/<USER>/<REPO>/main/boot.ps1 | iex
#
# По умолчанию репозиторий EXAM-REPO — замените на свой (user/repo).
# Можно передать параметры: ... | iex   не поддерживает параметры,
# поэтому клонируем в фиксированную папку %USERPROFILE%\exam-deploy.

param(
    [string]$Repo = 'EXAM-REPO',          # <-- например 'ivanov/exam-deploy'
    [string]$Branch = 'main',
    [string]$Dest = "$env:USERPROFILE\exam-deploy"
)

$ErrorActionPreference = 'Stop'

if ($Repo -eq 'EXAM-REPO') {
    Write-Host 'Укажите репозиторий: $Repo = ''user/exam-deploy'' внутри файла boot.ps1' -ForegroundColor Red
    exit 1
}

$zip = Join-Path $env:TEMP 'exam-deploy.zip'
$url = "https://codeload.github.com/$Repo/zip/$Branch"

Write-Host "Скачиваю $url ..." -ForegroundColor Cyan
Invoke-WebRequest -Uri $url -OutFile $zip -UseBasicParsing

if (Test-Path $Dest) { Remove-Item $Dest -Recurse -Force }
New-Item -ItemType Directory -Path (Split-Path $Dest -Parent) -Force | Out-Null
Expand-Archive -Path $zip -DestinationPath (Join-Path $env:TEMP 'exam-deploy-extract') -Force
$inner = Get-ChildItem (Join-Path $env:TEMP 'exam-deploy-extract') -Directory | Select-Object -First 1
Move-Item $inner.FullName $Dest -Force
Remove-Item $zip -Force
Remove-Item (Join-Path $env:TEMP 'exam-deploy-extract') -Recurse -Force

Write-Host "Готово: $Dest" -ForegroundColor Green
Set-Location $Dest
powershell -NoProfile -ExecutionPolicy Bypass -File "$Dest\run.ps1" @args