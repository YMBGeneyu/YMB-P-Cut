#!/bin/zsh
set -eu
cd -- "$(dirname -- "$0")"
export PATH="/opt/homebrew/bin:/usr/local/bin:$PATH"
trap 'print "安裝未完成，請保留上方錯誤訊息。"; read "?按 Enter 離開。"' ZERR
if ! command -v brew >/dev/null; then
  print '這台 Mac 尚未安裝 Homebrew，請交由維護人員安裝後再執行。'
  exit 1
fi
brew install python@3.11 python-tk@3.11 ffmpeg-full
brew_prefix="$(brew --prefix)"
export PATH="$brew_prefix/opt/ffmpeg-full/bin:$PATH"
print '重建本工具專用的 .venv 執行環境；產品素材不會變動。'
"$brew_prefix/opt/python@3.11/bin/python3.11" -m venv --clear .venv
.venv/bin/python -m pip install -r requirements-mac.lock.txt
.venv/bin/python -c 'import whisper; whisper._download(whisper._MODELS["base"], "models", False)'
.venv/bin/python doctor.py
print '安裝完成。請使用「開始.command」。'
read '?按 Enter 離開。'
