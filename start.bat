@echo off
rem ===========================================================================
rem  zjnote one-click launcher (Windows side; double-click to run)
rem
rem  v1.34.0 (round 33) -- LIFECYCLE REWRITE. Why:
rem   1. User report: "start.bat says OK but the zjnote server never goes away".
rem      v1.32.0 started a HIDDEN detached daemon by default (setsid) and told
rem      the user to run stop.bat -- so closing the window did NOT stop it.
rem      NEW DEFAULT: the server runs FOREGROUND in THIS window.
rem      Close the window (or Ctrl+C) => server stops. No second window, no
rem      orphan process. The old hidden behaviour is now opt-in:
rem          start.bat --background
rem   2. User report: "features went backwards after start.bat". Root cause:
rem      the launcher only probed /api/v1/health and then REUSED whatever was
rem      running -- including an OLD-version daemon (page keeps serving old code).
rem      NEW: compare the health version with the local code version; on a
rem      mismatch stop the old one first and start fresh (and say so).
rem   3. New switches (ASCII only, cmd-safe):
rem          start.bat              foreground (default; close window = stop)
rem          start.bat --background hidden daemon (close window != stop)
rem          start.bat --stop       stop the server and exit
rem          start.bat --check      environment self-check only
rem          start.bat --port 8790  preferred port
rem  Env overrides: ZJNOTE_NO_BROWSER=1 (do not open a browser)
rem                 ZJNOTE_FOREGROUND=0 (same as --background)
rem ===========================================================================
setlocal EnableExtensions EnableDelayedExpansion
title zjnote launcher
cd /d "%~dp0"

rem v1.54.0: default matches the header (foreground); --background opts into hidden daemon.
set "MODE=foreground"
set "PORTARG="
set "DO_STOP=0"
set "DO_CHECK=0"
set "RESTART=0"
:PARSE_ARGS
if "%~1"=="" goto ARGS_DONE
if /i "%~1"=="--restart" ( set "RESTART=1" & shift & goto PARSE_ARGS )
if /i "%~1"=="--background" ( set "MODE=background" & shift & goto PARSE_ARGS )
if /i "%~1"=="--foreground" ( set "MODE=foreground" & shift & goto PARSE_ARGS )
if /i "%~1"=="--stop"       ( set "DO_STOP=1" & shift & goto PARSE_ARGS )
if /i "%~1"=="--check"      ( set "DO_CHECK=1" & shift & goto PARSE_ARGS )
if /i "%~1"=="--port"       ( set "PORTARG=%~2" & shift & shift & goto PARSE_ARGS )
if /i "%~1"=="--trace"      ( set "TRACE=1" & shift & goto PARSE_ARGS )
if /i "%~1"=="-h"           goto USAGE
if /i "%~1"=="--help"       goto USAGE
echo [WARN] unknown option: %~1 (ignored)
shift
goto PARSE_ARGS
:ARGS_DONE
if /i "%ZJNOTE_FOREGROUND%"=="0" set "MODE=background"

echo ============================================================
echo   zjnote  -  local research workbench launcher
echo   mode: !MODE!
echo ============================================================
echo.

if not exist "%~dp0start.sh" (
  echo [FAILED] start.sh not found next to this .bat
  echo          Keep start.bat and start.sh in the same folder ^(repo root^).
  goto END
)

where wsl >nul 2>nul
if errorlevel 1 goto NO_WSL
wsl -e true >nul 2>nul
if errorlevel 1 goto NO_WSL

set "WSLDIR="
for /f "usebackq delims=" %%i in (`wsl wslpath -a "%~dp0." 2^>nul`) do set "WSLDIR=%%i"
if not defined WSLDIR goto NO_MAP
echo   Windows folder : %~dp0
echo   WSL path       : !WSLDIR!
echo.

rem ---------------------------------------------------------------- stop only
if "!DO_STOP!"=="1" (
  echo [stop] stopping the zjnote server ...
  wsl bash -c "cd '!WSLDIR!' && ./start.sh --stop"
  goto END
)

rem ---------------------------------------------------------------- self check
if "!DO_CHECK!"=="1" (
  echo [check] environment self-check ...
  wsl bash -c "cd '!WSLDIR!' && ./start.sh --check"
  if errorlevel 1 goto ENV_FAIL
  goto END
)

rem ---------------------------------------------------------------- boot (v1.45)
rem P0: one WSL call does the whole chain (find/start server + wait ready + open browser).
rem It prints a single ZJNOTE_READY line; the bat no longer runs 4-6 wsl.exe calls
rem and no longer polls tasklist to guess whether a browser came up.
set "BOOTOUT=%TEMP%\zjnote-boot-%RANDOM%.txt"
set "TRACEARG="
if defined TRACE set "TRACEARG=--trace"
set "PORTARG2="
if defined PORTARG set "PORTARG2=--port !PORTARG!"
rem Round 50 (B1-05): the boot branch MUST forward "do not open a browser".
rem Old implementation only honoured ZJNOTE_NO_BROWSER on the background branch,
rem so the setting was silently ignored (~6s wasted). Windows env vars do NOT
rem propagate into WSL, so the flag has to be passed explicitly as an argument.
rem NOTE: keep this .bat ASCII-only. UTF-8 CJK inside REM lines corrupts cmd's
rem line parser (reproduced 2026-12-10: the next REM got executed as a command).
rem Round 51 (2026-12-10): the browser is opened by THIS .bat after READY.
rem Why: in the boot path start.sh starts the opener in a BACKGROUND subshell and
rem exits immediately; `wsl bash -c ...` tears the process tree down before
rem cmd.exe/start runs -> no browser window ever appears (exactly the user's
rem "start.bat shows READY but the page never opens").  Opening from the Windows
rem side is deterministic (same code path as --background / OPEN_URL).
set "NOOPENARG=--no-open"
echo [1/1] boot: self-check + server + readiness + browser (one WSL call)
echo ------------------------------------------------------------
wsl bash -c "cd '!WSLDIR!' && ./start.sh --boot !PORTARG2! !NOOPENARG! !TRACEARG!" > "!BOOTOUT!" 2>&1
set "BOOTRC=!errorlevel!"
type "!BOOTOUT!"
set "READY="
for /f "usebackq tokens=2,3,4,5" %%a in (`findstr /b /c:"ZJNOTE_READY" "!BOOTOUT!"`) do set "READY=%%a %%b %%c %%d"
del "!BOOTOUT!" >nul 2>nul
if not defined READY goto BOOT_FAILED
rem READY = "version=.. port=.. pid=.. url=.." -> pull the port, then open the URL here.
set "READY_PORT="
rem READY value = "version=.. port=.. pid=.. url=.." -> token 2 is port=..
for /f "tokens=2" %%p in ("!READY!") do (
  for /f "tokens=2 delims==" %%q in ("%%p") do set "READY_PORT=%%q"
)
if defined READY_PORT set "URL=http://127.0.0.1:!READY_PORT!/"
if /i not "%ZJNOTE_NO_BROWSER%"=="1" (
  call :OPEN_URL
)
echo.
echo ============================================================
echo   READY - !READY!
echo ============================================================
echo   Stop with:  start.bat --stop   (or stop.bat)
goto END

:BOOT_FAILED
echo.
echo [FAILED] launcher did not report READY (exit=!BOOTRC!).
echo          Run start.bat --trace and read data\logs\start-trace-*.log
goto END
rem ---------------------------------------------------------------- start it
:START_SERVER
echo [1/2] Environment check
echo       ^(first run installs Python deps, 1-2 minutes - do not close^)
echo ------------------------------------------------------------
wsl bash -c "cd '!WSLDIR!' && ./start.sh --check"
if errorlevel 1 goto ENV_FAIL
echo.
echo [2/2] Starting the server ...
echo.

if /i "!MODE!"=="background" goto START_BACKGROUND

rem ---- FOREGROUND (default): this window IS the server window -------------
echo   The server runs in THIS window.
echo   Stop it with Ctrl+C, or by CLOSING THIS WINDOW.
echo   ^(for a detached server use:  start.bat --background^)
echo.
if defined PORTARG (
  wsl bash -c "cd '!WSLDIR!' && ./start.sh --port !PORTARG!"
) else (
  wsl bash -c "cd '!WSLDIR!' && ./start.sh"
)
echo.
echo   Server stopped.
goto END

rem ---- BACKGROUND (opt-in): hidden daemon, this window closes itself --------
:START_BACKGROUND
if not exist "%~dp0start-hidden.vbs" (
  echo [WARN] start-hidden.vbs missing -- falling back to foreground.
  goto START_SERVER
)
set "HIDDEN=1"
wscript //nologo "%~dp0start-hidden.vbs" "!WSLDIR!"
echo      started hidden  ^(log: data\logs\server-YYYYMMDD.log^)
call :WAIT_HEALTH 40
if not defined HVER (
  echo      [WARN] hidden start did not answer in ~40s -- see the log file.
  goto END
)
set "URL=http://127.0.0.1:!HPORT!/"
echo.
echo ============================================================
echo   READY - v!HVER! on port !HPORT!
echo ============================================================
if /i "%ZJNOTE_NO_BROWSER%"=="1" goto BG_NOBROWSER
call :OPEN_URL
:BG_NOBROWSER
echo.
echo   The server keeps running after this window closes.
echo   To stop it:  start.bat --stop    ^(or stop.bat^)
echo   Log file  :  data\logs\server-YYYYMMDD.log
ping -n 3 127.0.0.1 >nul 2>nul
goto END

rem ---------------------------------------------------------------- helpers
:WAIT_HEALTH
rem wait up to %1 * 2 seconds for /api/v1/health, refresh HVER/HPORT
set "HVER="
set "HPORT="
for /l %%k in (1,1,%1) do (
  if not defined HVER (
    for /f "usebackq tokens=1,2,3" %%a in (`wsl bash -c "cd '!WSLDIR!' && ./start.sh --health-version" 2^>nul`) do (
      set "HVER=%%a"
      set "HPORT=%%b"
    )
    ping -n 3 127.0.0.1 >nul 2>nul
  )
)
exit /b 0

:OPEN_URL
rem Three-level fallback; sets OPENED=1 on success (detected by a browser process).
set "OPENED=0"
if not defined URL exit /b 0
start "" "!URL!"
call :BROWSER_UP
if "!OPENED!"=="1" exit /b 0
rundll32 url.dll,FileProtocolHandler "!URL!" >nul 2>nul
call :BROWSER_UP
if "!OPENED!"=="1" exit /b 0
powershell -NoProfile -Command "Start-Process '!URL!'" >nul 2>nul
call :BROWSER_UP
if "!OPENED!"=="1" exit /b 0
echo.
echo [WARN] Could not open a browser automatically.
echo        Open this address manually:  !URL!
pause
exit /b 0

:BROWSER_UP
rem Give it ~2s, then look for a known browser process.
set "OPENED=0"
ping -n 3 127.0.0.1 >nul 2>nul
for %%b in (chrome.exe msedge.exe firefox.exe brave.exe opera.exe vivaldi.exe iexplore.exe) do (
  tasklist /fi "imagename eq %%b" 2>nul | find /i "%%b" >nul && set "OPENED=1"
)
exit /b 0

rem ---------------------------------------------------------------- failures
:USAGE
echo Usage:
echo   start.bat              foreground (default): close window = stop server
echo   start.bat --background hidden daemon: window closes, server keeps running
echo   start.bat --stop       stop the server
echo   start.bat --check      environment self-check only
echo   start.bat --port 8790  preferred port
goto END

:NO_WSL
echo [FAILED] Windows Subsystem for Linux ^(WSL^) is not usable.
echo          Install it once in an ADMIN PowerShell:   wsl --install
goto END
:NO_MAP
echo [FAILED] Could not map this folder to a WSL path.
echo          Make sure WSL is installed and this folder is reachable from it.
goto END
:ENV_FAIL
echo ------------------------------------------------------------
echo [FAILED] Environment check did not pass.
echo          Fix the issue shown above, then run this file again.
goto END

:END
echo.
echo Done. You can close this window.
endlocal
exit /b 0
