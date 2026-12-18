@echo off
chcp 65001 >nul
rem ============================================================
rem 兼容旧用法。现在统一用 build_exe.py（一次产出两个 exe）：
rem   浏览器桥接生图服务.exe   +   Toonflow配置补丁.exe
rem ============================================================
cd /d "%~dp0"
python build_exe.py
pause
