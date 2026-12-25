@echo off
chcp 936 >nul
cd /d "%~dp0"

if not exist "..\.venv\Scripts\python.exe" (
  echo 未找到共享虚拟环境 ..\.venv\Scripts\python.exe
  pause
  exit /b 1
)

"..\.venv\Scripts\python.exe" -m PyInstaller build.spec --noconfirm
if errorlevel 1 (
  echo.
  echo 打包失败。
  pause
  exit /b 1
)

echo.
echo 打包完成：dist\NiuMaWorkbench\NiuMaWorkbench.exe
pause
