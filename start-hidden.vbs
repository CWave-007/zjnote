' =============================================================================
'  zjnote hidden launcher (v1.29.0 / P8)
'
'  Why this file exists:
'    Double-clicking start.bat used to leave TWO console windows on screen:
'    "zjnote launcher" (cmd) and "zjnote server" (the WSL bash window running
'    uvicorn). The user asked for a single window -- the browser.
'
'  What it does:
'    Runs `wsl bash -c "cd '<wsl dir>' && ./start.sh --daemon"` with window style 0
'    (hidden) and waits for that command -- which returns in ~1 second because
'    --daemon detaches the server with setsid. Everything the server prints goes
'    to data/logs/server-YYYYMMDD.log, the only place to look when it fails.
'
'  Rollback:
'    Set ZJNOTE_SHOW_WINDOWS=1 before running start.bat (or delete this file);
'    start.bat then falls back to the old visible `start "zjnote server" ...`.
'
'  ASCII only on purpose: a .vbs with non-ASCII text can break on some locales.
' =============================================================================
Option Explicit

Dim sh, wslDir, cmd
If WScript.Arguments.Count < 1 Then
  WScript.StdErr.WriteLine "usage: start-hidden.vbs <wsl-dir>"
  WScript.Quit 2
End If

wslDir = WScript.Arguments(0)
If InStr(wslDir, "'") > 0 Then
  ' A single quote would break the bash quoting below; refuse instead of
  ' silently starting in the wrong directory.
  WScript.StdErr.WriteLine "refuse: directory contains a single quote: " & wslDir
  WScript.Quit 3
End If

Set sh = CreateObject("WScript.Shell")
cmd = "wsl bash -c ""cd '" & wslDir & "' && ./start.sh --daemon"""
' 0 = hidden window, True = wait for it.
' Waiting is CORRECT here and it is not slow: --daemon detaches the server
' with setsid and returns in about a second. Using False (fire and forget) was
' measured to lose the child entirely when the caller is a short-lived process.
sh.Run cmd, 0, True
WScript.Quit 0
