@echo off
chcp 65001 >nul
rem ============================================================
rem 夸克（调试模式）启动器
rem 混元生图通道需要夸克开放 CDP 调试端口，桥接服务通过它驱动元宝网页版。
rem 端口默认 9336，桥接会自动在 9336/9335/9334/9333 里找可用端口。
rem 注意：必须用双击本文件的方式启动，别在自动化会话里派生进程
rem       （会被 Job Object 一起回收，夸克 30 秒后就消失了）。
rem ============================================================
taskkill /IM quark.exe /F >nul 2>&1
timeout /t 3 /nobreak >nul
start "" "C:\Program Files\Quark\quark.exe" --remote-debugging-port=9336
echo 夸克已启动（调试端口 9336）。可以关掉这个窗口。
timeout /t 3 /nobreak >nul
