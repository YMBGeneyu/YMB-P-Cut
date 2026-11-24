@echo off
chcp 65001 >nul
cd /d "%~dp0"
if not exist ".venv\Scripts\python.exe" (
  echo 尚未安裝，請先雙擊「安裝 Windows.bat」。
  pause
  exit /b 1
)
".venv\Scripts\python.exe" doctor.py
pause

