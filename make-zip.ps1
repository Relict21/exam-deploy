<#
make-zip.ps1 — собрать чистый архив проекта для загрузки на GitHub через веб-интерфейс
(без git: github.com -> Add file -> Upload files).

    .\make-zip.ps1            # создаст exam-deploy.zip рядом
    .\make-zip.ps1 -Out C:\x\exam-deploy.zip
#>
param([string]$Out)
$ErrorActionPreference = 'Stop'
Set-Location -Path $PSScriptRoot

$exclude = @('\\build\\', '\\reports\\', '\\__pycache__\\', '\\.git\\')
$root = (Get-Item $PSScriptRoot).FullName.TrimEnd('\')
$zip = if ($Out) { $Out } else { Join-Path $PSScriptRoot 'exam-deploy.zip' }
if (Test-Path $zip) { Remove-Item $zip -Force }

$files = Get-ChildItem -Path $root -Recurse -File | Where-Object {
    $p = $_.FullName
    -not ($exclude | Where-Object { $p -like ("*" + $_) + "*" })
}
Add-Type -AssemblyName System.IO.Compression.FileSystem
$stream = [System.IO.Compression.ZipFile]::Open($zip, 'Create')
try {
    foreach ($f in $files) {
        $rel = $f.FullName.Substring($root.Length + 1)
        [System.IO.Compression.ZipFileExtensions]::CreateEntryFromFile($stream, $f.FullName, "exam-deploy/$rel") | Out-Null
    }
} finally {
    $stream.Dispose()
}
Write-Host "Архив: $zip ($((Get-Item $zip).Length) байт, файлов: $($files.Count))" -ForegroundColor Green
Write-Host "Загрузите на https://github.com/new -> Add file -> Upload files" -ForegroundColor Cyan