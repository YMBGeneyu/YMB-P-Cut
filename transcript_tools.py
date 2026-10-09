"""Project glossary operations with traceable transcript backups."""
from __future__ import annotations

import json
import shutil
import uuid
from datetime import datetime
from pathlib import Path
from typing import Any


def _read(path: Path, default: Any) -> Any:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return default


def _write(path: Path, value: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f".{path.name}.{uuid.uuid4().hex}.tmp")
    temporary.write_text(json.dumps(value, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    temporary.replace(path)


def glossary_path(project: Path) -> Path:
    return Path(project).resolve() / "glossary.json"


def load_glossary(project: Path) -> dict[str, str]:
    value = _read(glossary_path(project), {})
    if not isinstance(value, dict):
        raise ValueError("glossary.json 必須是「錯字: 正確文字」物件")
    result: dict[str, str] = {}
    for wrong, correct in value.items():
        wrong_text, correct_text = str(wrong).strip(), str(correct).strip()
        if not wrong_text or not correct_text or wrong_text == correct_text:
            continue
        result[wrong_text] = correct_text
    return result


def save_glossary(project: Path, glossary: dict[str, str]) -> Path:
    cleaned: dict[str, str] = {}
    for wrong, correct in glossary.items():
        wrong_text, correct_text = str(wrong).strip(), str(correct).strip()
        if not wrong_text or not correct_text:
            raise ValueError("錯字與正確文字都不能空白")
        if wrong_text == correct_text:
            raise ValueError("錯字與正確文字不能相同")
        cleaned[wrong_text] = correct_text
    path = glossary_path(project)
    _write(path, cleaned)
    return path


def correct_text(text: str, glossary: dict[str, str]) -> tuple[str, int]:
    result, replacements = str(text), 0
    # Longer phrases first so a short entry cannot consume part of a long one.
    for wrong, correct in sorted(glossary.items(), key=lambda item: len(item[0]), reverse=True):
        count = result.count(wrong)
        if count:
            result = result.replace(wrong, correct)
            replacements += count
    return result, replacements


def apply_to_rows(rows: Any, glossary: dict[str, str]) -> tuple[list[Any], int]:
    if not isinstance(rows, list):
        raise ValueError("逐字稿必須是陣列")
    changed, replacements = [], 0
    for row in rows:
        if not isinstance(row, dict):
            changed.append(row)
            continue
        item = dict(row)
        corrected, count = correct_text(str(item.get("text", "")), glossary)
        if count:
            item.setdefault("text_before_glossary", str(item.get("text", "")))
            item["text"] = corrected
            item["glossary_corrected_at"] = datetime.now().astimezone().isoformat(timespec="seconds")
            replacements += count
        changed.append(item)
    return changed, replacements


def _backup(transcript: Path, project: Path, label: str = "glossary") -> Path:
    directory = Path(project).resolve() / "transcripts" / "backups"
    directory.mkdir(parents=True, exist_ok=True)
    destination = directory / f"{transcript.stem}-{label}-{datetime.now().strftime('%Y%m%d-%H%M%S')}-{uuid.uuid4().hex[:6]}.json"
    shutil.copy2(transcript, destination)
    return destination


def apply_to_transcript(project: Path, transcript: Path, *, backup: bool = True) -> dict[str, Any]:
    project, transcript = Path(project).resolve(), Path(transcript).resolve()
    transcript.relative_to(project)
    glossary = load_glossary(project)
    rows = _read(transcript, None)
    corrected, count = apply_to_rows(rows, glossary)
    backup_path = None
    if count:
        if backup:
            backup_path = _backup(transcript, project)
        _write(transcript, corrected)
    return {"file": transcript.relative_to(project).as_posix(), "replacements": count,
            "backup": backup_path.relative_to(project).as_posix() if backup_path else None}


def apply_to_project(project: Path) -> dict[str, Any]:
    project = Path(project).resolve()
    sources = _read(project / "sources.json", [])
    if not isinstance(sources, list):
        raise ValueError("sources.json 格式錯誤")
    files: list[dict[str, Any]] = []
    for source in sources:
        relative = source.get("transcript_file") if isinstance(source, dict) else None
        if not isinstance(relative, str):
            continue
        path = (project / relative).resolve()
        if path.is_file():
            result = apply_to_transcript(project, path, backup=True)
            if result["replacements"]:
                files.append(result)
    return {"files_changed": len(files), "replacements": sum(item["replacements"] for item in files), "files": files}
