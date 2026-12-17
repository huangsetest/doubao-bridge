@echo off
rem Quark debug launcher (CDP 9336). ASCII-only, CRLF.
taskkill /IM quark.exe /F >nul 2>&1
timeout /t 3 /nobreak >nul
start "" "C:\Program Files\Quark\quark.exe" --remote-debugging-port=9336 --proxy-pac-url="file:///C:/Users/Administrator/.workbuddy/gh-proxy.pac"
echo Quark started (debug port 9336, PAC enabled). You can close this window.
timeout /t 3 /nobreak >nul
