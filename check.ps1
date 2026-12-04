param([switch]$Quiet)

$root = $PSScriptRoot
$prefix = Join-Path $root ".condaenv"

if (-not (Test-Path (Join-Path $prefix "python.exe"))) {
    Write-Host "Окружение не найдено. Запустите .\install.ps1" -ForegroundColor Red
    exit 1
}

$env:PATH = "$prefix;$prefix\Library\mingw-w64\bin;$prefix\Library\usr\bin;$prefix\Library\bin;$prefix\Scripts;$env:PATH"
$env:GST_PLUGIN_SCANNER = "$prefix\Library\libexec\gstreamer-1.0\gst-plugin-scanner.exe"
$env:GST_PLUGIN_PATH_1_0 = "$prefix\Library\lib\gstreamer-1.0"

Push-Location $root
try {
    & (Join-Path $prefix "python.exe") (Join-Path $root "check.py")
    exit $LASTEXITCODE
} finally {
    Pop-Location
}
