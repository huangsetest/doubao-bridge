@echo off
rem 静默启动豆包生图桥接（无黑框）
rem 老写法 "start /min python.exe bridge.py" 会在任务栏留一个最小化的黑框，
rem 而且直接拉 bridge 绕过了看门狗；现在统一交给 启动桥接.vbs + watchdog.py。
start "" /b wscript.exe //nologo "C:\doubao-bridge\启动桥接.vbs"
