"""Local readiness checks. Never uploads data or installs packages."""
from __future__ import annotations

import argparse
import hashlib
import importlib.metadata
import json
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent


def run_check() -> list[dict[str, object]]:
    results = []

    def record(name, ok, detail):
        results.append({"name": name, "ok": bool(ok), "detail": str(detail)})

    record("Python 環境", Path(sys.prefix).resolve() == (ROOT / ".venv").resolve(),
           f"{sys.version.split()[0]} / {sys.prefix}")
    packages = ["openai-whisper", "opencc-python-reimplemented", "torch", "numpy", "numba", "tiktoken", "keyring"]
    if sys.platform == "darwin":
        packages.extend(["mlx", "mlx-whisper"])
    installer = "安裝 Windows.bat" if sys.platform == "win32" else "重新安裝.command"
    for package in packages:
        try:
            version = importlib.metadata.version(package)
            record(package, True, version)
        except importlib.metadata.PackageNotFoundError:
            record(package, False, f"尚未安裝；請執行{installer}")
    try:
        process = subprocess.run([sys.executable, "-c", "import tkinter; print(tkinter.TkVersion)"],
                                 capture_output=True, text=True, timeout=20)
        record("視窗套件", process.returncode == 0,
               process.stdout.strip() if process.returncode == 0 else "請重新安裝含 Tcl/Tk 的 Python 3.11")
    except (OSError, subprocess.SubprocessError) as exc:
        record("視窗套件", False, str(exc))
    try:
        model_name = "small" if sys.platform == "win32" else "base"
        process = subprocess.run(
            [sys.executable, "-c", f"import whisper,torch; print(whisper._MODELS['{model_name}'])"],
            text=True, capture_output=True, timeout=60,
        )
        if process.returncode:
            raise RuntimeError(process.stderr[-800:])
        expected_hash = process.stdout.strip().splitlines()[-1].split("/")[-2]
        model = ROOT / f"models/{model_name}.pt"
        digest = hashlib.sha256()
        with model.open("rb") as handle:
            for block in iter(lambda: handle.read(1024 * 1024), b""):
                digest.update(block)
        record("轉錄模型完整性", digest.hexdigest() == expected_hash, f"{model_name}.pt SHA-256 比對")
    except (OSError, RuntimeError, IndexError, subprocess.SubprocessError) as exc:
        record("轉錄模型完整性", False, str(exc))

    whisper_cli = (ROOT / ".venv/Scripts/whisper.exe" if sys.platform == "win32"
                   else ROOT / ".venv/bin/whisper")
    try:
        if sys.platform == "win32":
            valid = whisper_cli.is_file()
        else:
            first_line = whisper_cli.read_text().splitlines()[0]
            expected = str(ROOT / ".venv/bin/python")
            # A moved venv can keep a stale executable shebang. Reinstallation repairs it.
            valid = first_line.startswith("#!") and Path(first_line[2:]).is_file()
            if first_line.startswith("#!") and ".venv/bin/python" in first_line:
                valid = valid and first_line[2:] == expected
        record("轉錄啟動路徑", valid, "有效" if valid else f"環境可能搬移過；請執行{installer}")
    except (OSError, IndexError) as exc:
        record("轉錄啟動路徑", False, str(exc))

    for name in ("ffmpeg", "ffprobe"):
        candidates = [Path(prefix) / "opt/ffmpeg-full/bin" / name
                      for prefix in ("/opt/homebrew", "/usr/local")]
        executable = next((str(p) for p in candidates if p.is_file()), shutil.which(name))
        try:
            if not executable:
                raise RuntimeError("請安裝 ffmpeg-full")
            args = [executable, "-hide_banner", "-filters"] if name == "ffmpeg" else [executable, "-version"]
            process = subprocess.run(args, capture_output=True, text=True, timeout=20)
            ok = process.returncode == 0
            if name == "ffmpeg":
                ok = ok and any(" ass " in line for line in process.stdout.splitlines())
            record(name, ok, executable if ok else "無法執行或缺少 ASS 字幕功能")
        except (OSError, RuntimeError, subprocess.SubprocessError) as exc:
            record(name, False, str(exc))

    font = ROOT / "assets/fonts/NotoSansCJKtc-Regular.otf"
    try:
        with font.open("rb") as handle:
            valid = handle.read(4) == b"OTTO"
        record("繁體中文字體", valid, font.name)
    except OSError as exc:
        record("繁體中文字體", False, str(exc))
    record("字體授權檔", (ROOT / "assets/fonts/OFL.txt").is_file(), "OFL.txt")
    try:
        import project_store
        data_root=project_store.projects_root()
        with tempfile.TemporaryFile(dir=data_root) as handle:
            handle.write(b"local-ready-check")
        record("專案資料夾寫入", True, data_root)
    except (OSError, ImportError) as exc:
        record("專案資料夾寫入", False, str(exc))
    free = shutil.disk_usage(ROOT).free / (1024 ** 3)
    record("可用空間", free >= 2, f"{free:.1f} GiB；長片與多支輸出需更多空間")
    return results


def main() -> int:
    parser = argparse.ArgumentParser(description="本機剪片環境檢查（不傳送資料）")
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args()
    results = run_check()
    if args.json:
        print(json.dumps(results, ensure_ascii=False, indent=2))
    else:
        for item in results:
            print(f"{'✓' if item['ok'] else '✗'} {item['name']}：{item['detail']}")
        print("環境檢查通過。" if all(item['ok'] for item in results) else "尚有項目需修復，請保留以上訊息。")
    return 0 if all(item["ok"] for item in results) else 1


if __name__ == "__main__":
    raise SystemExit(main())
