@echo off
setlocal
cd /d "%~dp0"
if not exist "input.mp4" (
    echo Положите input.mp4 рядом с record.bat и запустите снова.
    pause
    exit /b 1
)
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0run.ps1" "filesrc location=input.mp4 ! decodebin ! videoconvert ! video/x-raw,format=BGR,interlace-mode=progressive ! ptpeople model=best.pt person-class=0 interval=1 ! videoconvert ! video/x-raw,format=I420 ! x264enc bitrate=8000 speed-preset=slow ! matroskamux ! filesink location=people.mkv"
echo.
echo Результат: people.mkv
pause
