"""Quiet Windows launcher that records startup failures without a console window."""
from __future__ import annotations

import traceback
from datetime import datetime
from pathlib import Path


ROOT = Path(__file__).resolve().parent


def main() -> int:
    try:
        import gui
        return int(gui.main())
    except Exception as exc:
        log = ROOT / "gui.log"
        with log.open("a", encoding="utf-8") as handle:
            handle.write(f"\n[{datetime.now().astimezone().isoformat(timespec='seconds')}] Windows 啟動失敗\n")
            traceback.print_exc(file=handle)
        try:
            from tkinter import messagebox
            messagebox.showerror("YMB P-Cut 啟動失敗", f"{exc}\n\n錯誤紀錄：{log}")
        except Exception:
            pass
        return 1


if __name__ == "__main__":
    raise SystemExit(main())

