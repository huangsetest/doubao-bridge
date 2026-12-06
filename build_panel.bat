@echo off
chcp 65001 >nul
rem 重新打包桌面控制面板（改了 bridge_panel.py 后跑这个）
set PY=C:\Users\Administrator\AppData\Local\Programs\Python\Python312\python.exe
cd /d C:\doubao-bridge
"%PY%" -m PyInstaller --noconfirm --onefile --windowed ^
  --name BridgePanel ^
  --icon "C:\doubao-bridge\bridge.ico" ^
  --hidden-import psutil ^
  --distpath "C:\doubao-bridge\dist" ^
  --workpath "C:\doubao-bridge\build" ^
  --specpath "C:\doubao-bridge\build" ^
  "C:\doubao-bridge\bridge_panel.py"
if errorlevel 1 goto fail
copy /y "C:\doubao-bridge\dist\BridgePanel.exe" "C:\Users\Administrator\Desktop\豆包桥接服务.exe" >nul
echo.
echo 打包完成，已复制到桌面。
goto end
:fail
echo 打包失败，看上面的报错。
:end
pause
