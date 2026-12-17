@echo off
chcp 65001 >nul
rem ============================================================
rem Quark debug launcher (CDP port 9336)
rem Bridge auto-finds among 9336/9335/9334/9333.
rem PAC: only GitHub + dola.com go through 127.0.0.1:10808.
rem Double-click to start. Do NOT spawn from automation sessions
rem (Job Object reaps the process; quark dies after ~30s).
rem ============================================================
taskkill /IM quark.exe /F >nul 2>&1
timeout /t 3 /nobreak >nul
start "" "C:\Program Files\Quark\quark.exe" --remote-debugging-port=9336 --proxy-pac-url="file:///C:/Users/Administrator/.workbuddy/gh-proxy.pac"
echo Quark started (debug port 9336, PAC enabled). You can close this window.
timeout /t 3 /nobreak >nul
