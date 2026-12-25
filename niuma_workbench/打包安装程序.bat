@echo off
chcp 936 >nul
cd /d "%~dp0"

set "ISCC=%LOCALAPPDATA%\Programs\Inno Setup 6\ISCC.exe"
if not exist "%ISCC%" set "ISCC=C:\Program Files (x86)\Inno Setup 6\ISCC.exe"
if not exist "%ISCC%" set "ISCC=C:\Program Files\Inno Setup 6\ISCC.exe"
if not exist "%ISCC%" (
  echo 未找到 Inno Setup 6。
  echo 可执行以下命令安装：winget install JRSoftware.InnoSetup
  pause
  exit /b 1
)

if not exist "dist\NiuMaWorkbench\NiuMaWorkbench.exe" (
  echo 未找到 dist\NiuMaWorkbench\NiuMaWorkbench.exe，请先运行 build_exe.bat。
  pause
  exit /b 1
)

"%ISCC%" installer.iss
if errorlevel 1 (
  echo.
  echo 安装器打包失败。
  pause
  exit /b 1
)

echo.
echo 安装器已生成：installer_output\牛马工作台_安装程序_v0.9.0.exe
pause
