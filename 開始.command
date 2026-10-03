#!/bin/zsh
cd -- "$(dirname -- "$0")" || exit 1
export PATH="/opt/homebrew/opt/ffmpeg-full/bin:/usr/local/opt/ffmpeg-full/bin:/opt/homebrew/bin:/usr/local/bin:$PATH"
if [[ ! -x .venv/bin/python ]]; then
  print '本工具環境尚未安裝，請先執行「重新安裝.command」。'
  read '?按 Enter 離開。'
  exit 1
fi
.venv/bin/python doctor.py || {
  read '?環境檢查未通過，請保留訊息。按 Enter 離開。'
  exit 1
}
.venv/bin/python gui.py
if [[ $? -ne 0 ]]; then
  read '?啟動失敗，請保留上方錯誤訊息。按 Enter 離開。'
fi
