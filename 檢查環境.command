#!/bin/zsh
cd -- "$(dirname -- "$0")" || exit 1
if [[ -x .venv/bin/python ]]; then
  .venv/bin/python doctor.py
else
  print '請先執行「重新安裝.command」。'
fi
read '?檢查結束，按 Enter 離開。'
