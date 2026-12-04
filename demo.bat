@echo off
setlocal
cd /d "%~dp0"
if not exist "input.mp4" (
    echo Положите input.mp4 рядом с demo.bat и запустите снова.
    pause
    exit /b 1
)
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0run.ps1" "filesrc location=input.mp4 ! decodebin ! videoconvert ! video/x-raw,format=BGR,interlace-mode=progressive ! ptpeople model=best.pt person-class=0 interval=5 ! videoconvert ! autovideosink"
echo.
pause
