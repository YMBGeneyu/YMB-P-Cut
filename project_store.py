"""Persistent project location settings kept outside the application bundle."""
from __future__ import annotations

import json
import os
import shutil
import sys
import uuid
from datetime import datetime
from pathlib import Path
from typing import Any


def settings_dir() -> Path:
    override = os.environ.get("YMB_PCUT_SETTINGS_DIR")
    if override:
        return Path(override).expanduser().resolve()
    if sys.platform == "win32":
        appdata = os.environ.get("APPDATA")
        return (Path(appdata) if appdata else Path.home() / "AppData" / "Roaming") / "YMB P-Cut"
    return Path.home() / "Library" / "Application Support" / "YMB P-Cut"


def default_projects_root() -> Path:
    override = os.environ.get("YMB_PCUT_PROJECTS_ROOT")
    return Path(override).expanduser().resolve() if override else Path.home() / "Documents" / "YMB P-Cut Projects"


def _settings_path() -> Path:
    return settings_dir() / "settings.json"


def load_settings() -> dict[str, Any]:
    path = _settings_path()
    if not path.is_file():
        return {"projects_root": str(default_projects_root()), "recent_projects": []}
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {"projects_root": str(default_projects_root()), "recent_projects": []}
    if not isinstance(value, dict):
        value = {}
    value.setdefault("projects_root", str(default_projects_root()))
    value.setdefault("recent_projects", [])
    return value


def save_settings(value: dict[str, Any]) -> None:
    path = _settings_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f".{path.name}.{uuid.uuid4().hex}.tmp")
    temporary.write_text(json.dumps(value, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    temporary.replace(path)


def projects_root() -> Path:
    root = Path(str(load_settings()["projects_root"])).expanduser().resolve()
    root.mkdir(parents=True, exist_ok=True)
    return root


def set_projects_root(root: Path) -> Path:
    root = Path(root).expanduser().resolve()
    root.mkdir(parents=True, exist_ok=True)
    settings = load_settings()
    settings["projects_root"] = str(root)
    save_settings(settings)
    return root


def remember_project(project: Path) -> None:
    project = Path(project).expanduser().resolve()
    settings = load_settings()
    recents = [str(project)] + [str(Path(item).expanduser().resolve()) for item in settings.get("recent_projects", [])
                                if str(Path(item).expanduser().resolve()) != str(project)]
    settings["recent_projects"] = recents[:20]
    save_settings(settings)


def recent_projects() -> list[Path]:
    result: list[Path] = []
    for value in load_settings().get("recent_projects", []):
        path = Path(str(value)).expanduser().resolve()
        if path.is_dir():
            result.append(path)
    return result


def move_project_to_trash(project: Path) -> Path:
    project = Path(project).expanduser().resolve()
    root = projects_root()
    try:
        project.relative_to(root)
    except ValueError as exc:
        raise ValueError("只能刪除目前專案儲存位置內的專案") from exc
    trash = root / ".trash"
    trash.mkdir(parents=True, exist_ok=True)
    destination = trash / f"{project.name}-{datetime.now().strftime('%Y%m%d-%H%M%S')}-{uuid.uuid4().hex[:6]}"
    shutil.move(str(project), str(destination))
    settings = load_settings()
    settings["recent_projects"] = [item for item in settings.get("recent_projects", [])
                                   if Path(str(item)).expanduser().resolve() != project]
    save_settings(settings)
    return destination
