@echo off
rem Stop the zjnote server started by start.bat / start.sh
rem Delayed expansion is REQUIRED: the script uses !WSLDIR! below. Without it
rem cmd passes the literal string "!WSLDIR!" to bash (v1.29.0 P8 found this:
rem stop.bat had never worked, it just printed 'No such file or directory').
setlocal EnableExtensions EnableDelayedExpansion
cd /d "%~dp0"
echo Stopping zjnote ...
set "WSLDIR="
for /f "usebackq delims=" %%i in (`wsl wslpath -a "%~dp0." 2^>nul`) do set "WSLDIR=%%i"
if not defined WSLDIR (
  echo [FAILED] Cannot map this folder into WSL.
  goto END
)
wsl bash -c "cd '!WSLDIR!' && ./start.sh --stop"
:END
echo.
pause
exit /b
