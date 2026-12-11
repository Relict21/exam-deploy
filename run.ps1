#Единая точка входа для Windows (PowerShell).
#Примеры:
#  .\run.ps1                          # мастер настройки (рекомендуется)
#  .\run.ps1 -c config\variant1.json  # запуск по готовому конфигу
#  .\run.ps1 -c config\variant1.json --only net,vlan
#  .\run.ps1 -c config\variant4.json --dry-run

$ErrorActionPreference = 'Stop'
Set-Location -Path $PSScriptRoot

function Resolve-Python {
    foreach ($c in @('python', 'py', 'python3')) {
        $cmd = Get-Command $c -ErrorAction SilentlyContinue
        if ($cmd) {
            try {
                & $c --version *>&1 | Out-Null
                return $c
            } catch {}
        }
    }
    return $null
}

$Py = Resolve-Python
if (-not $Py) {
    Write-Host "Не найден Python. Установите Python 3.8+ (https://www.python.org/) и повторите." -ForegroundColor Red
    exit 127
}

$prevEap = $ErrorActionPreference
$ErrorActionPreference = 'Continue'
$null = & $Py -c "import paramiko" 2>&1
$ErrorActionPreference = $prevEap
if ($LASTEXITCODE -ne 0) {
    Write-Host "[i] paramiko не установлен - будет использован ssh/plink CLI." -ForegroundColor Yellow
    Write-Host "    Установить: $Py -m pip install paramiko" -ForegroundColor Yellow
}

& $Py exam.py @args
exit $LASTEXITCODE