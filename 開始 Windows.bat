@echo off
chcp 65001 >nul
cd /d "%~dp0"
if not exist ".venv\Scripts\pythonw.exe" (
  echo 尚未安裝 Windows 執行環境，請先雙擊「安裝 Windows.bat」。
  pause
  exit /b 1
)
start "YMB P-Cut" ".venv\Scripts\pythonw.exe" "windows_launcher.py"

