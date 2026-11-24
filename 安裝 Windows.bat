@echo off
chcp 65001 >nul
cd /d "%~dp0"
powershell.exe -NoProfile -ExecutionPolicy Bypass -File "%~dp0安裝 Windows.ps1"
if errorlevel 1 (
  echo.
  echo 安裝未完成，請保留上方訊息給維護人員。
  pause
  exit /b 1
)
echo.
echo 安裝完成。之後請雙擊「開始 Windows.bat」。
pause

