@echo off
rem Quark debug launcher (CDP 9336). ASCII-only, CRLF.
rem PAC is optional: set BRIDGE_PAC=<abs path> to enable a proxy PAC.
taskkill /IM quark.exe /F >nul 2>&1
timeout /t 3 /nobreak >nul
set "QEXE=C:\Program Files\Quark\quark.exe"
if not exist "%QEXE%" (
  echo [ERROR] Quark not found: %QEXE%
  pause
  exit /b 1
)
if defined BRIDGE_PAC (
  start "" "%QEXE%" --remote-debugging-port=9336 --proxy-pac-url="file:///%BRIDGE_PAC%"
  echo Quark started (debug 9336, PAC: %BRIDGE_PAC%)
) else (
  start "" "%QEXE%" --remote-debugging-port=9336
  echo Quark started (debug 9336, no PAC). Set BRIDGE_PAC to enable a proxy PAC.
)
timeout /t 3 /nobreak >nul
