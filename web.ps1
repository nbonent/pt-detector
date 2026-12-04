param(
    [string]$Image = "plan_test.jpg",
    [string]$Model = "best.pt",
    [int]$Port = 8080,
    [Parameter(ValueFromRemainingArguments = $true)][string[]]$Rest
)

$root = $PSScriptRoot
$prefix = Join-Path $root ".condaenv"
Set-Location $root

if (-not (Test-Path (Join-Path $prefix "python.exe"))) {
    Write-Host "Окружение не найдено, запускаю установку..." -ForegroundColor Yellow
    & (Join-Path $root "install.ps1")
    if (-not (Test-Path (Join-Path $prefix "python.exe"))) { exit 1 }
}

if (-not [System.IO.Path]::IsPathRooted($Image)) {
    $Image = Join-Path $root $Image
}

$env:PATH = "$prefix;$prefix\Library\mingw-w64\bin;$prefix\Library\usr\bin;$prefix\Library\bin;$prefix\Scripts;$env:PATH"
$env:GST_PLUGIN_SCANNER = "$prefix\Library\libexec\gstreamer-1.0\gst-plugin-scanner.exe"
$env:GST_PLUGIN_PATH_1_0 = "$prefix\Library\lib\gstreamer-1.0"

$arguments = @(
    (Join-Path $root "orthophoto_stream.py"),
    "--image", $Image,
    "--model", $Model,
    "--output", "web",
    "--web-port", $Port
)
$arguments += $Rest

& (Join-Path $prefix "python.exe") @arguments
exit $LASTEXITCODE
