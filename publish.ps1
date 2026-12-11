<#
publish.ps1 — публикация проекта на GitHub одной командой (Windows).

    .\publish.cmd -Repo Relict21/exam-deploy
    .\publish.cmd -Repo Relict21/exam-deploy -GitName Relict21 -GitEmail you@github.com
    .\publish.cmd -Repo Relict21/exam-deploy -Public

Что делает:
  1) проверяет git (нет — предложит поставить через winget);
  2) git init (если ещё нет) и коммит;
  3) проверяет GitHub CLI (gh): нет — предложит поставить; не авторизован — проведёт gh auth login;
  4) создаёт репозиторий и пушит (gh repo create) либо печатает 2 команды для ручного remote.

Все внешние вызовы обёрнуты в try/catch: stderr от git/gh не роняет скрипт.
#>
param(
    [string]$Repo,          # например 'Relict21/exam-deploy' (по умолчанию = имя папки)
    [switch]$Public,        # публичный репозиторий (по умолчанию приватный)
    [string]$Name,          # имя репозитория (по умолчанию = имя папки)
    [string]$Desc = 'exam-deploy: задания ИРПО (4 варианта), запуск одной командой',
    [string]$GitName,
    [string]$GitEmail
)

$ErrorActionPreference = 'Stop'
Set-Location -Path $PSScriptRoot
$projectDir = (Get-Item $PSScriptRoot).FullName
if (-not $Name) { $Name = (Get-Item $PSScriptRoot).Name }
if (-not $Repo) { $Repo = $Name }

function Resolve-Tool([string]$n) {
    $c = Get-Command $n -ErrorAction SilentlyContinue
    if ($c) { return $c.Source }
    return $null
}

# Выполнить внешнюю программу, не роняя скрипт на stderr / неё нулевом коде
function Invoke-External {
    param([string]$File, [string[]]$Arguments, [switch]$Quiet)
    try {
        if ($Quiet) {
            & $File @Arguments *>&1 | Out-Null
        } else {
            & $File @Arguments
        }
        return $true
    } catch {
        return $false
    }
}

function ExitCodeOf([string]$File, [string[]]$Arguments) {
    try { & $File @Arguments *>&1 | Out-Null } catch { }
    return $LASTEXITCODE
}

# --- 1. git ----------------------------------------------------------------
$git = Resolve-Tool 'git'
if (-not $git) {
    Write-Host "git не найден." -ForegroundColor Yellow
    $w = Resolve-Tool 'winget'
    if ($w) {
        $ans = Read-Host "Установить git через winget? (y/n)"
        if ($ans -match '^[yYаА]') {
            Invoke-External -File $w -Arguments @('install', '--id', 'Git.Git', '-e',
                '--source', 'winget', '--accept-package-agreements', '--accept-source-agreements')
            $env:Path = [System.Environment]::GetEnvironmentVariable('Path', 'Machine') + ';' +
                         [System.Environment]::GetEnvironmentVariable('Path', 'User')
            $git = Resolve-Tool 'git'
        }
    }
    if (-not $git) {
        Write-Host "Установите git (https://git-scm.com/download/win) и повторите." -ForegroundColor Red
        exit 127
    }
}

# --- 2. репозиторий + коммит ----------------------------------------------
if (-not (Test-Path (Join-Path $projectDir '.git'))) {
    if (-not (Invoke-External -File $git -Arguments @('init', '-b', 'main') -Quiet)) {
        # старые git не знают -b; тогда init + checkout ветки
        Invoke-External -File $git -Arguments @('init') -Quiet | Out-Null
        Invoke-External -File $git -Arguments @('checkout', '-b', 'main') -Quiet | Out-Null
    }
}
if (-not (Test-Path (Join-Path $projectDir '.gitignore'))) {
    'build/' + "`n" + 'reports/' + "`n" + '__pycache__/' |
        Set-Content -Path (Join-Path $projectDir '.gitignore') -Encoding utf8
}

# личность коммитов: git config без --local читает и global (вне репо не падает)
$haveName = ''
try { $haveName = (& $git config user.name 2>$null | Out-String).Trim() } catch { $haveName = '' }
if (-not $haveName) {
    $n = if ($GitName) { $GitName } else { Read-Host 'Имя для коммитов (например Relict21)' }
    $e = if ($GitEmail) { $GitEmail } else { Read-Host 'Email для коммитов (ваш GitHub email)' }
    if ($n -and $e) {
        Invoke-External -File $git -Arguments @('config', '--local', 'user.name', $n) | Out-Null
        Invoke-External -File $git -Arguments @('config', '--local', 'user.email', $e) | Out-Null
    } else {
        Write-Host "Личность коммитов не задана. Задайте вручную:" -ForegroundColor Yellow
        Write-Host "  git config --local user.name  <имя>"
        Write-Host "  git config --local user.email <email@github>"
        Write-Host "  или перезапустите: .\publish.cmd -Repo $Repo -GitName <имя> -GitEmail <email>"
    }
}

Invoke-External -File $git -Arguments @('add', '-A') -Quiet | Out-Null
$statusOutput = ''
try { $statusOutput = (& $git status --porcelain 2>$null | Out-String).Trim() } catch { }
if ($statusOutput) {
    if (-not (Invoke-External -File $git -Arguments @('commit', '-m',
            'exam-deploy: 4 варианта ИРПО, запуск одной командой') -Quiet)) {
        Write-Host "Коммит не удался — проверьте личность коммитов (см. выше)." -ForegroundColor Yellow
    } else {
        Write-Host "Коммит создан." -ForegroundColor Green
    }
} else {
    Write-Host "Нечего коммитить — всё уже в коммите." -ForegroundColor DarkGray
}

# --- 3. GitHub CLI ---------------------------------------------------------
$gh = Resolve-Tool 'gh'
if (-not $gh) {
    Write-Host "gh CLI не найден (создаёт репозиторий без браузера)." -ForegroundColor Yellow
    $w = Resolve-Tool 'winget'
    if ($w) {
        $ans = Read-Host "Установить GitHub CLI через winget? (y/n)"
        if ($ans -match '^[yYаА]') {
            Invoke-External -File $w -Arguments @('install', '--id', 'GitHub.cli', '-e',
                '--source', 'winget', '--accept-package-agreements', '--accept-source-agreements')
            $env:Path = [System.Environment]::GetEnvironmentVariable('Path', 'Machine') + ';' +
                         [System.Environment]::GetEnvironmentVariable('Path', 'User')
            $gh = Resolve-Tool 'gh'
        }
    }
}

if ($gh) {
    # "gh auth status" пишет в stderr и возвращает 1 — через ExitCodeOf это не роняет скрипт
    $authCode = ExitCodeOf -File $gh -Arguments @('auth', 'status')
    if ($authCode -ne 0) {
        Write-Host "Нужна авторизация в GitHub — открывается браузер." -ForegroundColor Cyan
        $ok = Invoke-External -File $gh -Arguments @('auth', 'login',
                 '--hostname', 'github.com', '--git-protocol', 'https', '--web')
        if (-not $ok) {
            $ok = Invoke-External -File $gh -Arguments @('auth', 'login', '-h', 'github.com', '-p', 'https', '-w')
        }
        $authCode = ExitCodeOf -File $gh -Arguments @('auth', 'status')
    }

    if ($authCode -eq 0) {
        $vis = if ($Public) { '--public' } else { '--private' }
        $created = Invoke-External -File $gh -Arguments @('repo', 'create', $Repo, $vis,
            '--source', $projectDir, '--remote', 'origin', '--push', '--description', $Desc)
        if ($created) {
            Invoke-External -File $gh -Arguments @('repo', 'view', $Repo, '--web') | Out-Null
            Write-Host "Готово: репозиторий $Repo создан и запушен." -ForegroundColor Green
            exit 0
        }
        Write-Host "gh repo create не удался (возможно, репозиторий уже существует)." -ForegroundColor Yellow
    } else {
        Write-Host "gh не авторизован." -ForegroundColor Yellow
    }
}

# --- 4. ручной путь --------------------------------------------------------
Write-Host @"

git готов: коммит сделан, осталось создать репозиторий:
  1) откройте https://github.com/new и создайте репозиторий '$Repo' (private/public)
  2) выполните:
       git remote add origin https://github.com/$Repo.git
       git push -u origin main

пример для вашего аккаунта (подставьте свой логин):
       git remote add origin https://github.com/<ВАШ_ЛОГИН>/$Repo.git
       git push -u origin main
"@ -ForegroundColor Cyan