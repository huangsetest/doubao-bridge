' Silent launcher for the bridge watchdog (no console window).
' Double-click this file, or put a shortcut in the Startup folder.
' NOTE: keep this file ASCII-only. wscript.exe reads .vbs as ANSI,
' so UTF-8 Chinese comments break the parser and pop a hidden error dialog.
'
' Dedup is handled by watchdog.py itself (it reads watchdog.pid and exits
' if another instance is already alive), so this script only launches.
Set sh = CreateObject("WScript.Shell")
sh.CurrentDirectory = "C:\doubao-bridge"
sh.Run """C:\Users\Administrator\AppData\Local\Programs\Python\Python312\pythonw.exe"" ""C:\doubao-bridge\watchdog.py""", 0, False
