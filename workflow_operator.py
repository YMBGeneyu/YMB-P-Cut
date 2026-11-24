#!/usr/bin/env python3
"""Operator-friendly entry point for the local video factory."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import unicodedata
import uuid
from datetime import datetime
from pathlib import Path
from typing import Any


APP_DIR = Path(__file__).resolve().parent
DEFAULT_PRODUCT = APP_DIR / "products" / "first-product"
FACTORY = APP_DIR / "factory.py"
VIDEO_EXTENSIONS = {".mp4", ".mov", ".m4v", ".mkv", ".webm"}
PRODUCT_ID_PATTERN = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{0,63}")


class OperatorError(Exception):
    """An expected error that can be shown without a traceback."""


def read_json(path: Path) -> Any:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError as exc:
        raise OperatorError(f"找不到檔案：{path}") from exc
    except json.JSONDecodeError as exc:
        raise OperatorError(f"JSON 格式錯誤：{path}（第 {exc.lineno} 行）") from exc


def write_json(path: Path, data: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f".{path.name}.{uuid.uuid4().hex}.tmp")
    temporary.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    temporary.replace(path)


def run_factory(product: Path, command: str) -> bool:
    result = subprocess.run([sys.executable, str(FACTORY), command, str(product)], check=False)
    if result.returncode:
        print("本次未完成；請依上方訊息處理。", file=sys.stderr)
        return False
    return True


def ensure_product(product: Path) -> None:
    if (product / "config.json").is_file() and (product / "sources.json").is_file():
        return
    if product.exists() and any(product.iterdir()):
        raise OperatorError(f"產品資料夾已有內容但缺少設定檔，為避免覆蓋請交給維護人員：{product}")
    print(f"首次使用，建立預設產品資料夾：{product}")
    if not run_factory(product, "init"):
        raise OperatorError("無法建立產品資料夾")


def parse_dragged_path(raw: str) -> Path:
    # A pasted Finder path is often plain text.  Prefer it verbatim when it
    # already names an existing item so spaces and apostrophes are not treated
    # as shell syntax.  Dragged paths with quoting/backslash escapes still use
    # shlex below.
    stripped = raw.strip()
    plain = Path(stripped).expanduser()
    if stripped and plain.exists():
        return plain.resolve()
    try:
        parts = shlex.split(stripped)
    except ValueError as exc:
        raise OperatorError(f"路徑格式無法辨識：{exc}") from exc
    if len(parts) != 1:
        raise OperatorError("請一次拖入一個檔案或資料夾")
    return Path(parts[0]).expanduser().resolve()


def safe_stem(value: str, fallback: str = "video") -> str:
    normalized = unicodedata.normalize("NFKD", value).encode("ascii", "ignore").decode("ascii")
    cleaned = re.sub(r"[^A-Za-z0-9_-]+", "-", normalized).strip("-_").lower()
    return (cleaned or fallback)[:48]


def unique_path(directory: Path, original_name: str) -> Path:
    suffix = Path(original_name).suffix.lower()
    stem = safe_stem(Path(original_name).stem)
    candidate = directory / f"{stem}{suffix}"
    number = 2
    while candidate.exists():
        candidate = directory / f"{stem}-{number}{suffix}"
        number += 1
    return candidate


def unique_source_id(stem: str, used: set[str]) -> str:
    base = safe_stem(stem, "source")
    candidate = base
    number = 2
    while candidate in used:
        candidate = f"{base}-{number}"
        number += 1
    used.add(candidate)
    return candidate


def file_sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def load_sources(product: Path) -> list[dict[str, Any]]:
    sources = read_json(product / "sources.json")
    if not isinstance(sources, list) or any(not isinstance(item, dict) for item in sources):
        raise OperatorError("sources.json 格式錯誤，請交給維護人員")
    return sources


def _source_metadata(media: Path, *, original_name: str | None = None,
                     original_path: str | None = None,
                     imported_at: str | None = None) -> dict[str, Any]:
    stat = media.stat()
    return {
        "original_name": original_name or media.name,
        "original_path": original_path,
        "imported_name": media.name,
        "size_bytes": stat.st_size,
        "sha256": file_sha256(media),
        "imported_at": imported_at or datetime.now().astimezone().isoformat(timespec="seconds"),
    }


def register_media(product: Path, import_metadata: dict[str, dict[str, Any]] | None = None) -> int:
    sources = load_sources(product)
    media_dir = product / "media"
    media_dir.mkdir(parents=True, exist_ok=True)
    known = {str(item.get("file")) for item in sources}
    used_ids = {str(item.get("id")) for item in sources}
    known_hashes: set[str] = set()
    metadata_changed = False
    for source in sources:
        relative = source.get("file")
        if not isinstance(relative, str):
            continue
        media = (product / relative).resolve()
        try:
            media.relative_to(product.resolve())
        except ValueError:
            continue
        if not media.is_file():
            continue
        digest = file_sha256(media)
        known_hashes.add(digest)
        defaults = _source_metadata(media, imported_at=datetime.fromtimestamp(
            media.stat().st_mtime
        ).astimezone().isoformat(timespec="seconds"))
        changed = False
        for key, value in defaults.items():
            if key not in source or (key == "sha256" and source.get(key) != value):
                source[key] = value
                changed = True
        if "tags" not in source:
            source["tags"] = []
            changed = True
        if changed:
            metadata_changed = True
    added = 0
    for media in sorted(media_dir.iterdir(), key=lambda path: path.name.casefold()):
        if not media.is_file() or media.suffix.lower() not in VIDEO_EXTENSIONS:
            continue
        relative = f"media/{media.name}"
        if relative in known:
            continue
        digest = file_sha256(media)
        if digest in known_hashes:
            continue
        source_id = unique_source_id(media.stem, used_ids)
        metadata = (import_metadata or {}).get(relative) or _source_metadata(media)
        sources.append({
            "id": source_id,
            "file": relative,
            "transcript_file": f"transcripts/{source_id}.json",
            **metadata,
            "sha256": digest,
            "tags": [],
        })
        known.add(relative)
        known_hashes.add(digest)
        added += 1
    if added or metadata_changed:
        write_json(product / "sources.json", sources)
    return added


def import_media(product: Path, supplied: Path) -> tuple[int, int]:
    if not (product / "config.json").is_file() or not (product / "sources.json").is_file():
        raise OperatorError("產品尚未初始化完成，請先新增或選取有效產品，再匯入影片。")
    load_sources(product)
    if not supplied.exists():
        raise OperatorError(f"找不到：{supplied}")
    if supplied.is_file():
        candidates = [supplied]
    elif supplied.is_dir():
        candidates = sorted(
            (path for path in supplied.rglob("*") if path.is_file()),
            key=lambda path: str(path).casefold(),
        )
    else:
        raise OperatorError(f"不是一般檔案或資料夾：{supplied}")
    candidates = [path for path in candidates if path.suffix.lower() in VIDEO_EXTENSIONS]
    if not candidates:
        raise OperatorError("沒有找到支援的影片（mp4、mov、m4v、mkv、webm）")
    media_dir = product / "media"
    media_dir.mkdir(parents=True, exist_ok=True)
    added = register_media(product)
    known_hashes = {
        str(source.get("sha256")) for source in load_sources(product) if source.get("sha256")
    }
    copied = 0
    imported: dict[str, dict[str, Any]] = {}
    for source in candidates:
        if source.parent.resolve() == media_dir.resolve():
            continue
        digest = file_sha256(source)
        if digest in known_hashes:
            continue
        destination = unique_path(media_dir, source.name)
        shutil.copy2(source, destination)
        imported[f"media/{destination.name}"] = _source_metadata(
            destination,
            original_name=source.name,
            original_path=str(source.resolve()),
        )
        known_hashes.add(digest)
        copied += 1
    return copied, added + register_media(product, imported)


def affected_drafts(product: Path, source_ids: list[str]) -> list[str]:
    """Return draft/plan paths that refer to any selected source ID."""
    wanted = set(source_ids)
    affected: list[str] = []
    for path in sorted((product / "plans").glob("**/*.json")):
        try:
            document = read_json(path)
        except OperatorError:
            continue
        if any(f'"source_id": "{source_id}"' in json.dumps(document, ensure_ascii=False)
               for source_id in wanted):
            affected.append(path.relative_to(product).as_posix())
    return affected


def _project_trash(product: Path) -> Path:
    trash = product / ".trash" / datetime.now().strftime("%Y%m%d-%H%M%S-%f")
    trash.mkdir(parents=True, exist_ok=False)
    return trash


def delete_transcripts(product: Path, source_ids: list[str]) -> list[str]:
    sources = load_sources(product)
    wanted = set(source_ids)
    moved: list[str] = []
    trash: Path | None = None
    for source in sources:
        if str(source.get("id")) not in wanted:
            continue
        relative = source.get("transcript_file")
        if not isinstance(relative, str):
            continue
        path = (product / relative).resolve()
        try:
            path.relative_to(product.resolve())
        except ValueError as exc:
            raise OperatorError("逐字稿路徑不可離開專案資料夾") from exc
        if path.is_file():
            trash = trash or _project_trash(product)
            destination = trash / "transcripts" / path.name
            destination.parent.mkdir(parents=True, exist_ok=True)
            shutil.move(str(path), str(destination))
            moved.append(relative)
    return moved


def remove_sources(product: Path, source_ids: list[str]) -> list[str]:
    sources = load_sources(product)
    wanted = set(source_ids)
    remaining: list[dict[str, Any]] = []
    trash: Path | None = None
    moved: list[str] = []
    for source in sources:
        if str(source.get("id")) not in wanted:
            remaining.append(source)
            continue
        for field in ("file", "transcript_file"):
            relative = source.get(field)
            if not isinstance(relative, str):
                continue
            path = (product / relative).resolve()
            try:
                path.relative_to(product.resolve())
            except ValueError as exc:
                raise OperatorError(f"{field} 路徑不可離開專案資料夾") from exc
            if path.is_file():
                trash = trash or _project_trash(product)
                destination = trash / field / path.name
                destination.parent.mkdir(parents=True, exist_ok=True)
                shutil.move(str(path), str(destination))
                moved.append(relative)
    write_json(product / "sources.json", remaining)
    return moved


def prompt_text(label: str, current: str) -> str:
    value = input(f"{label} [{current}]：").strip()
    return value or current


def prompt_number(label: str, current: int, low: int, high: int) -> int:
    while True:
        raw = input(f"{label} [{current}]：").strip()
        if not raw:
            return current
        try:
            value = int(raw)
        except ValueError:
            print("請輸入整數。")
            continue
        if low <= value <= high:
            return value
        print(f"請輸入 {low}～{high}。")


def configure_product(product: Path) -> None:
    config = read_json(product / "config.json")
    if not isinstance(config, dict):
        raise OperatorError("config.json 格式錯誤，請交給維護人員")
    current_id = str(config.get("product_id") or "product-demo")
    while True:
        product_id = prompt_text("產品代號（英數、_、-）", current_id)
        if PRODUCT_ID_PATTERN.fullmatch(product_id):
            break
        print("請使用 1～64 個英文字母、數字、底線或連字號，並以英數字開頭。")
    theme = config.get("theme") if isinstance(config.get("theme"), dict) else {}
    theme_name = prompt_text("本次主題", str(theme.get("name") or "產品重點"))
    current_keywords = theme.get("keywords") if isinstance(theme.get("keywords"), list) else ["產品"]
    keyword_default = "、".join(str(item) for item in current_keywords if str(item).strip()) or "產品"
    while True:
        raw_keywords = prompt_text("關鍵字（用逗號或頓號分隔）", keyword_default)
        keywords = [item.strip() for item in re.split(r"[,，、]", raw_keywords) if item.strip()]
        if keywords:
            break
        print("至少需要一個關鍵字。")
    target = prompt_number("目標秒數", int(config.get("target_seconds", 30)), 8, 180)
    count = prompt_number("輸出支數", int(config.get("count", 10)), 1, 300)
    cta = prompt_text("已核准 CTA", str(config.get("cta") or "立即了解更多"))
    config.update({
        "product_id": product_id,
        "theme": {"name": theme_name, "keywords": keywords},
        "target_seconds": target,
        "count": count,
        "cta": cta,
    })
    config.setdefault("font_file", None)
    config.setdefault("music_file", None)
    config.setdefault("music_volume", 0.10)
    write_json(product / "config.json", config)
    print("產品設定已儲存。")


def review_segments(product: Path) -> bool:
    entries: list[tuple[Path, list[Any], int, dict[str, Any], str]] = []
    for source in load_sources(product):
        transcript_value = source.get("transcript_file")
        if not isinstance(transcript_value, str):
            continue
        transcript_path = (product / transcript_value).resolve()
        try:
            transcript_path.relative_to(product.resolve())
        except ValueError as exc:
            raise OperatorError(f"逐字稿路徑離開產品資料夾：{transcript_value}") from exc
        if not transcript_path.is_file():
            continue
        transcript = read_json(transcript_path)
        if not isinstance(transcript, list):
            raise OperatorError(f"逐字稿格式錯誤：{transcript_path}")
        for index, segment in enumerate(transcript):
            if isinstance(segment, dict):
                entries.append((transcript_path, transcript, index, segment, str(source.get("id", "未知來源"))))
    if not entries:
        print("目前沒有可審核的逐字稿；請先匯入並轉錄影片。")
        return False
    print("\n請依實際畫面、語意與公司核准宣稱人工確認；此工具不提供 AI 法律或合規審核。")
    for display, (_, _, _, segment, source_id) in enumerate(entries, 1):
        status = "已核准" if segment.get("approved") is True else "未核准"
        try:
            timing = f"{float(segment.get('start', 0)):.1f}–{float(segment.get('end', 0)):.1f}s"
        except (TypeError, ValueError):
            timing = "時間格式錯誤"
        print(f"{display:>4}. [{source_id}] {timing} [{status}] {str(segment.get('text', '')).strip()}")
    action = input("動作：a 核准／r 拒絕／e 編輯文字／q 返回：").strip().lower()
    if action == "q" or action not in {"a", "r", "e"}:
        return False
    selection_label = "輸入要編輯的編號（可用逗號分隔）" if action == "e" else "輸入 all 或編號（可用逗號分隔）"
    selection = input(f"{selection_label}：").strip().lower()
    if selection == "all":
        chosen = set(range(1, len(entries) + 1))
    else:
        try:
            chosen = {int(item.strip()) for item in re.split(r"[,，]", selection) if item.strip()}
        except ValueError:
            print("編號格式不正確，未變更。")
            return False
        if not chosen or any(number < 1 or number > len(entries) for number in chosen):
            print("編號超出範圍，未變更。")
            return False
    changed: dict[Path, list[Any]] = {}
    updated = 0
    for display, (path, transcript, _, segment, _) in enumerate(entries, 1):
        if display in chosen:
            if action == "e":
                old_text = str(segment.get("text", ""))
                new_text = input(f"{display} 新文字 [{old_text}]：").strip()
                if not new_text or new_text == old_text:
                    continue
                segment.setdefault("original_text", old_text)
                segment["text"] = new_text
                segment["approved"] = False
            else:
                segment["approved"] = action == "a"
            changed[path] = transcript
            updated += 1
    for path, transcript in changed.items():
        write_json(path, transcript)
    print(f"已更新 {updated} 個選取項目；編輯後的文字會回到未核准。")
    return action == "a" and updated > 0


def needs_configuration(product: Path) -> bool:
    config = read_json(product / "config.json")
    if not isinstance(config, dict):
        return True
    theme = config.get("theme")
    if not isinstance(theme, dict):
        return True
    name = str(theme.get("name", "")).strip()
    keywords = theme.get("keywords")
    return (
        not name
        or name.startswith("請改")
        or not isinstance(keywords, list)
        or not keywords
        or any(not str(item).strip() or str(item).startswith("請填") for item in keywords)
    )


def has_approved_segments(product: Path) -> bool:
    for source in load_sources(product):
        transcript_value = source.get("transcript_file")
        if not isinstance(transcript_value, str):
            continue
        transcript_path = (product / transcript_value).resolve()
        if not transcript_path.is_file():
            continue
        transcript = read_json(transcript_path)
        if isinstance(transcript, list) and any(
            isinstance(segment, dict) and segment.get("approved") is True for segment in transcript
        ):
            return True
    return False


def guided_full_flow(product: Path) -> None:
    print("\n完整流程：設定主題 → 匯入 → 轉錄 → 人工核准 → 規劃與輸出")
    if needs_configuration(product):
        print("先完成產品與主題設定。")
        configure_product(product)
    supplied = parse_dragged_path(input("拖入一個影片或資料夾後按 Enter："))
    copied, added = import_media(product, supplied)
    print(f"匯入 {copied} 個影片，新增 {added} 筆來源；既有來源與核准狀態均保留。")
    if not load_sources(product):
        raise OperatorError("沒有可轉錄的來源影片")
    if not run_factory(product, "transcribe"):
        return
    if not review_segments(product):
        print("本次未完成新的人工核准，流程已停在審核階段。")
        return
    if not has_approved_segments(product):
        print("尚未核准任何片段，流程已停在審核階段；不會自動代為核准。")
        return
    if run_factory(product, "plan"):
        run_factory(product, "render")


def latest_render_directory(product: Path) -> Path:
    renders = product / "renders"
    candidates = [path for path in renders.iterdir() if path.is_dir()] if renders.is_dir() else []
    return max(candidates, key=lambda path: path.stat().st_mtime) if candidates else renders


def open_renders(product: Path) -> None:
    destination = latest_render_directory(product)
    destination.mkdir(parents=True, exist_ok=True)
    if sys.platform == "darwin":
        subprocess.run(["open", str(destination)], check=False)
    elif sys.platform == "win32":
        os.startfile(str(destination))
    else:
        print(f"成品資料夾：{destination}")


def interactive(product: Path) -> int:
    ensure_product(product)
    print("\n公司短影音工具 — 本機版")
    print(f"目前產品：{product}")
    while True:
        print("\n1 設定產品　2 匯入影片　3 轉錄　4 審核素材　5 規劃並輸出待審影片　6 開啟成品資料夾")
        print("7 完整流程：匯入 → 轉錄 → 人工核准 → 輸出　q 離開")
        choice = input("請選擇：").strip().lower()
        try:
            if choice == "q":
                return 0
            if choice == "1":
                configure_product(product)
            elif choice == "2":
                supplied = parse_dragged_path(input("拖入一個影片或資料夾後按 Enter："))
                copied, added = import_media(product, supplied)
                print(f"匯入 {copied} 個影片，新增 {added} 筆來源；既有來源與核准狀態均保留。")
            elif choice == "3":
                if not load_sources(product):
                    print("目前沒有來源影片；請先選 2 匯入。")
                else:
                    run_factory(product, "transcribe")
            elif choice == "4":
                review_segments(product)
            elif choice == "5":
                if run_factory(product, "plan"):
                    run_factory(product, "render")
            elif choice == "6":
                open_renders(product)
            elif choice == "7":
                guided_full_flow(product)
            else:
                print("請輸入 1～7 或 q。")
        except OperatorError as exc:
            print(f"錯誤：{exc}", file=sys.stderr)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="公司短影音工具操作入口")
    parser.add_argument("--product-dir", type=Path, default=DEFAULT_PRODUCT, help="產品資料夾")
    parser.add_argument("--import", dest="import_paths", action="append", type=Path, metavar="PATH",
                        help="非互動匯入一個影片或資料夾，可重複使用")
    parser.add_argument("--register", action="store_true", help="非互動登記 media/ 中尚未登記的影片")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    product = args.product_dir.expanduser().resolve()
    try:
        ensure_product(product)
        if args.import_paths or args.register:
            total_copied = 0
            total_added = 0
            for supplied in args.import_paths or []:
                copied, added = import_media(product, supplied.expanduser().resolve())
                total_copied += copied
                total_added += added
            if args.register:
                total_added += register_media(product)
            print(f"完成：匯入 {total_copied} 個影片，新增 {total_added} 筆來源。")
            return 0
        return interactive(product)
    except OperatorError as exc:
        print(f"錯誤：{exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except (KeyboardInterrupt, EOFError):
        print("\n已離開。")
