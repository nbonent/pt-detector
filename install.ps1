#Requires -Version 5.1
<#
    Установка ptpeople на Windows без прав администратора.
    Создаёт локальное окружение .condaenv (GStreamer + Python) и ставит torch/ultralytics.
#>
$ErrorActionPreference = "Stop"
$root = $PSScriptRoot
$envDir = Join-Path $root ".condaenv"
$tools = Join-Path $root ".tools"
$mm = Join-Path $tools "micromamba.exe"
$tar = Join-Path $tools "micromamba.tar.bz2"

Write-Host "=== pt-detector: установка ===" -ForegroundColor Cyan

if (Test-Path (Join-Path $envDir "python.exe")) {
    Write-Host "Окружение уже есть: $envDir"
} else {
    New-Item -ItemType Directory -Force $tools | Out-Null
    if (-not (Test-Path $mm)) {
        Write-Host "Скачиваю micromamba..."
        [Net.ServicePointManager]::SecurityProtocol = [Net.SecurityProtocolType]::Tls12
        Invoke-WebRequest -UseBasicParsing -Uri "https://micro.mamba.pm/api/micromamba/win-64/latest" -OutFile $tar
        tar -xjf $tar -C $tools Library/bin/micromamba.exe
        Move-Item (Join-Path $tools "Library\bin\micromamba.exe") $mm -Force
        Remove-Item (Join-Path $tools "Library") -Recurse -Force
        Remove-Item $tar -Force
    }
    $env:MAMBA_ROOT_PREFIX = Join-Path $tools "root"
    Write-Host "Создаю окружение (GStreamer 1.28 + Python 3.12), это несколько минут..."
    & $mm create -y -p $envDir -c conda-forge python=3.12 pygobject gst-python gstreamer gst-plugins-base gst-plugins-good gst-plugins-ugly gst-plugins-bad gst-libav
    if ($LASTEXITCODE -ne 0) { throw "Не удалось создать окружение (micromamba create)." }
}

$py = Join-Path $envDir "python.exe"
Write-Host "Ставлю ultralytics и torch (CPU)..."
& $py -m pip install --upgrade pip --quiet
& $py -m pip install "ultralytics>=8.3,<9"
if ($LASTEXITCODE -ne 0) { throw "Не удалось установить ultralytics (pip)." }

Write-Host ""
& (Join-Path $root "check.ps1")
Write-Host ""
Write-Host "Готово." -ForegroundColor Green
Write-Host "  демонстрация:  .\demo.bat"
Write-Host "  свой конвейер: .\run.ps1 '<pipeline>'"
