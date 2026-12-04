param([string]$Pipeline)

$root = $PSScriptRoot
$prefix = Join-Path $root ".condaenv"

if (-not (Test-Path (Join-Path $prefix "python.exe"))) {
    Write-Host "Окружение не найдено, запускаю установку..." -ForegroundColor Yellow
    & (Join-Path $root "install.ps1")
    if (-not (Test-Path (Join-Path $prefix "python.exe"))) { exit 1 }
}

if (-not $Pipeline) {
    Write-Host "Использование: .\run.ps1 '<gstreamer pipeline>'"
    Write-Host "Пример: .\run.ps1 'filesrc location=input.mp4 ! decodebin ! videoconvert ! video/x-raw,format=BGR,interlace-mode=progressive ! ptpeople model=best.pt person-class=0 interval=1 ! fakesink sync=false'"
    exit 2
}

$env:PATH = "$prefix;$prefix\Library\mingw-w64\bin;$prefix\Library\usr\bin;$prefix\Library\bin;$prefix\Scripts;$env:PATH"
$env:GST_PLUGIN_SCANNER = "$prefix\Library\libexec\gstreamer-1.0\gst-plugin-scanner.exe"
$env:GST_PLUGIN_PATH_1_0 = "$prefix\Library\lib\gstreamer-1.0"

& (Join-Path $prefix "python.exe") (Join-Path $root "run.py") $Pipeline
exit $LASTEXITCODE
