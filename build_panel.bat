@echo off
chcp 65001 >nul
rem ============================================================
rem 兼容旧用法。现在统一用 build_exe.py（一次产出两个 exe）：
rem    BrowserBridge.exe   +   ToonflowPatcher.exe
rem    （exe 名必须 ASCII：GitHub Release 会把中文资产名静默转义）
rem   本地另会复制一份中文别名：浏览器桥接生图服务.exe / Toonflow配置补丁.exe
rem ============================================================
cd /d "%~dp0"
python build_exe.py
pause
