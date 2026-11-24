"""Testable workflow state, project summaries, history, and review metadata."""
from __future__ import annotations

import json
import math
import os
import re
import subprocess
import sys
import uuid
from collections import Counter
from datetime import datetime
from pathlib import Path
from typing import Any


def read_json(path: Path, default: Any = None) -> Any:
    try:
        return json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return default


def write_json(path: Path, value: Any) -> None:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f".{path.name}.{uuid.uuid4().hex}.tmp")
    temporary.write_text(json.dumps(value, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    temporary.replace(path)


def split_product_terms(value: Any) -> list[str]:
    if isinstance(value, list):
        raw = "\n".join(str(item) for item in value)
    else:
        raw = str(value or "")
    result: list[str] = []
    seen: set[str] = set()
    for term in re.split(r"[、,，\n\r]+", raw):
        cleaned = term.strip()
        key = cleaned.casefold()
        if cleaned and key not in seen:
            seen.add(key)
            result.append(cleaned)
    return result


def parse_time_ranges(value: Any) -> list[dict[str, Any]]:
    """Parse optional ``source mm:ss–mm:ss`` ranges for persistent briefs."""
    if isinstance(value, list):
        result: list[dict[str, Any]] = []
        for item in value:
            if not isinstance(item, dict):
                raise ValueError("時段必須是物件陣列")
            source_id = item.get("source_id")
            start, end = item.get("start"), item.get("end")
            if source_id is not None and (not isinstance(source_id, str) or not source_id.strip()):
                raise ValueError("時段 source_id 格式錯誤")
            if not isinstance(start, (int, float)) or not isinstance(end, (int, float)) or start < 0 or end <= start:
                raise ValueError("時段開始與結束時間無效")
            result.append({"source_id": source_id.strip() if isinstance(source_id, str) else None,
                           "start": round(float(start), 3), "end": round(float(end), 3)})
        return result
    raw = str(value or "").strip()
    if not raw:
        return []
    result = []
    pattern = re.compile(r"^(?:(?P<source>[A-Za-z0-9_-]+)\s*[: ]\s*)?(?P<sm>\d+):(?P<ss>[0-5]\d)\s*[–—-]\s*(?P<em>\d+):(?P<es>[0-5]\d)$")
    for entry in re.split(r"[\n,，;；]+", raw):
        cleaned = entry.strip()
        if not cleaned:
            continue
        match = pattern.fullmatch(cleaned)
        if not match:
            raise ValueError(f"時段格式錯誤「{cleaned}」；請用 42:40–49:11 或 422 42:40–49:11")
        start = int(match["sm"]) * 60 + int(match["ss"])
        end = int(match["em"]) * 60 + int(match["es"])
        if end <= start:
            raise ValueError(f"時段結束必須晚於開始：{cleaned}")
        result.append({"source_id": match["source"] or None, "start": float(start), "end": float(end)})
    return result


def format_time_ranges(ranges: Any) -> str:
    values = parse_time_ranges(ranges)
    def stamp(seconds: float) -> str:
        whole = int(round(seconds)); return f"{whole // 60:02d}:{whole % 60:02d}"
    return "\n".join(f"{(item['source_id'] + ' ') if item['source_id'] else ''}{stamp(item['start'])}–{stamp(item['end'])}" for item in values)


def approved_time_ranges(project: Path) -> list[dict[str, Any]]:
    """Return de-duplicated source ranges from approved plans in this project."""
    found: dict[tuple[str, float, float], dict[str, Any]] = {}
    for path in Path(project).resolve().glob("plans/*/plan.json"):
        plan = read_json(path, {})
        for version in plan.get("versions", []) if isinstance(plan, dict) else []:
            for clip in version.get("sequence", []) if isinstance(version, dict) else []:
                if not isinstance(clip, dict):
                    continue
                try:
                    source_id, start, end = str(clip["source_id"]), float(clip["start"]), float(clip["end"])
                except (KeyError, TypeError, ValueError):
                    continue
                found[(source_id, start, end)] = {"source_id": source_id, "start": start, "end": end}
    return [found[key] for key in sorted(found)]


def planning_counts(draft: dict[str, Any]) -> dict[str, int]:
    versions = draft.get("versions", []) if isinstance(draft, dict) else []
    clean = sum(1 for item in versions if isinstance(item, dict) and not item.get("warnings"))
    warned = sum(1 for item in versions if isinstance(item, dict) and bool(item.get("warnings")))
    rejected = len([item for item in draft.get("rejected_versions", []) if isinstance(item, dict)]) if isinstance(draft, dict) else 0
    return {"passed": clean, "warned": warned, "rejected": rejected, "usable": clean + warned}


def transcript_quality(rows: Any, minimum_characters: int = 20) -> dict[str, Any]:
    texts = [str(row.get("text", "")).strip() for row in rows if isinstance(row, dict)] if isinstance(rows, list) else []
    normalized = [re.sub(r"[^0-9A-Za-z\u3400-\u9fff]+", "", text).casefold() for text in texts]
    normalized = [text for text in normalized if text]
    characters = sum(len(text) for text in normalized)
    counts = Counter(normalized)
    repeated_text, repeated_count = counts.most_common(1)[0] if counts else ("", 0)
    repeated_ratio = repeated_count / len(normalized) if normalized else 0.0
    repeated_character_ratio = (repeated_count * len(repeated_text) / characters) if characters else 0.0
    starts = [float(row.get("start", 0)) for row in rows if isinstance(row, dict) and isinstance(row.get("start"), (int, float))] if isinstance(rows, list) else []
    ends = [float(row.get("end", 0)) for row in rows if isinstance(row, dict) and isinstance(row.get("end"), (int, float))] if isinstance(rows, list) else []
    duration_minutes = max(0.0, (max(ends) - min(starts)) / 60) if starts and ends else 0.0
    characters_per_minute = characters / duration_minutes if duration_minutes else None
    phrase_counts: Counter[str] = Counter()
    for text in normalized:
        seen_phrases: set[str] = set()
        for size in range(4, min(9, len(text) + 1)):
            seen_phrases.update(text[index:index + size] for index in range(len(text) - size + 1))
        phrase_counts.update(seen_phrases)
    frequent_phrase, frequent_count = max(
        phrase_counts.items(), key=lambda item: (item[1], len(item[0])), default=("", 0)
    )
    frequent_phrase_ratio = frequent_count / len(normalized) if normalized else 0.0
    reasons: list[str] = []
    if len(normalized) >= 3 and repeated_count >= 2 and max(repeated_ratio, repeated_character_ratio) > 0.30:
        sample = next((text for text in texts if re.sub(r"[^0-9A-Za-z\u3400-\u9fff]+", "", text).casefold() == repeated_text), repeated_text)
        reasons.append(f"同一句「{sample[:30]}」重複 {repeated_count} 次，佔有效文字 {repeated_character_ratio:.0%}")
    if characters < minimum_characters:
        reasons.append(f"有效字數只有 {characters} 字，少於 {minimum_characters} 字")
    if len(normalized) >= 3 and frequent_count >= 2 and frequent_phrase_ratio > 0.30:
        reasons.append(f"高頻片語「{frequent_phrase}」出現在 {frequent_count}/{len(normalized)} 段（{frequent_phrase_ratio:.0%}）")
    if duration_minutes >= 1 and characters_per_minute is not None and characters_per_minute < 20:
        reasons.append(f"每分鐘有效字數只有 {characters_per_minute:.1f} 字，低於 20 字")
    return {
        "suspicious": bool(reasons), "reasons": reasons, "segment_count": len(normalized),
        "valid_characters": characters, "repeated_ratio": round(repeated_ratio, 4),
        "repeated_character_ratio": round(repeated_character_ratio, 4),
        "frequent_phrase": frequent_phrase, "frequent_phrase_ratio": round(frequent_phrase_ratio, 4),
        "duration_minutes": round(duration_minutes, 3),
        "characters_per_minute": round(characters_per_minute, 3) if characters_per_minute is not None else None,
    }


def source_state_usable(state: str) -> bool:
    value = str(state)
    return value == "已完成" or bool(re.fullmatch(r"\d+ 段需處理", value))


def render_result_summary(records: Any) -> dict[str, Any]:
    values = records if isinstance(records, list) else []
    success = sum(isinstance(item, dict) and item.get("status") == "rendered" for item in values)
    failed = sum(isinstance(item, dict) and item.get("status") != "rendered" for item in values)
    return {"success": success, "failed": failed, "text": f"成功 {success} 支、失敗 {failed} 支"}


def source_quality(project: Path, source: dict[str, Any]) -> dict[str, Any]:
    relative = source.get("transcript_file")
    if not isinstance(relative, str):
        return {"suspicious": False, "reasons": [], "segment_count": 0, "valid_characters": 0, "repeated_ratio": 0.0}
    return transcript_quality(read_json(Path(project) / relative, []))


def rendered_outputs(project: Path) -> list[dict[str, Any]]:
    project = Path(project).resolve()
    outputs: list[dict[str, Any]] = []
    for manifest_path in sorted((project / "renders").glob("*/manifest.json"), reverse=True):
        manifest = read_json(manifest_path, {})
        if not isinstance(manifest, dict):
            continue
        for index, video in enumerate(manifest.get("videos", [])):
            if not isinstance(video, dict):
                continue
            relative = video.get("output_file")
            output_path = project / relative if isinstance(relative, str) else None
            outputs.append({
                "manifest_path": manifest_path,
                "manifest_relative": manifest_path.relative_to(project).as_posix(),
                "record_index": index,
                "video_id": str(video.get("video_id") or video.get("export_id") or f"video-{index + 1}"),
                "export_id": str(video.get("export_id") or ""),
                "status": str(video.get("status") or "unknown"),
                "review_status": str(video.get("review_status") or "pending"),
                "output_path": output_path,
                "created_at": str(manifest.get("created_at") or ""),
                "error": str(video.get("error") or ""),
            })
    return outputs


def set_review_status(manifest_path: Path, record_index: int, status: str) -> dict[str, Any]:
    if status not in {"pending", "approved", "disabled"}:
        raise ValueError("review_status 必須是 pending、approved 或 disabled")
    manifest_path = Path(manifest_path)
    manifest = read_json(manifest_path)
    videos = manifest.get("videos") if isinstance(manifest, dict) else None
    if not isinstance(videos, list) or not 0 <= record_index < len(videos) or not isinstance(videos[record_index], dict):
        raise ValueError("找不到指定的成品紀錄")
    videos[record_index]["review_status"] = status
    videos[record_index]["reviewed_at"] = datetime.now().astimezone().isoformat(timespec="seconds")
    write_json(manifest_path, manifest)
    return videos[record_index]


def workflow_state(project: Path) -> dict[str, Any]:
    project = Path(project).resolve()
    valid = (project / "config.json").is_file() and (project / "sources.json").is_file()
    sources = read_json(project / "sources.json", []) if valid else []
    sources = sources if isinstance(sources, list) else []
    transcribed = 0
    for source in sources:
        if isinstance(source, dict) and isinstance(source.get("transcript_file"), str) and (project / source["transcript_file"]).is_file():
            transcribed += 1
    brief = read_json(project / "brief.json")
    drafts = list((project / "plans").glob("*/ai_draft.json"))
    draft_values = [read_json(path, {}) for path in drafts]
    usable_drafts = sum(bool(value.get("versions")) for value in draft_values if isinstance(value, dict))
    outputs = rendered_outputs(project) if valid else []
    if not valid:
        step, instruction = "建立專案", "現在請建立或開啟專案。"
    elif not sources:
        step, instruction = "匯入", "現在請匯入直播或廣告素材，完成後按「本機轉錄」。"
    elif not transcribed:
        step, instruction = "轉錄", "現在請按「本機轉錄」，完成後檢查逐字稿。"
    elif not isinstance(brief, dict):
        step, instruction = "填需求", "現在請填寫需求與產品，完成後按「儲存需求」。"
    elif not drafts:
        step, instruction = "選素材", "現在請選取可用素材，完成後到 AI 設定按「AI 規劃」。"
    elif not usable_drafts:
        step, instruction = "AI 規劃", "上次規劃沒有版本通過；請查看淘汰原因，調整需求或素材後再按「AI 規劃」。"
    elif not outputs:
        step, instruction = "核准輸出", "現在請檢查 AI 腳本，選取版本後按「核准選中並渲染」。"
    else:
        step, instruction = "查看成品", "成品已完成；請到專案首頁播放並標記通過或停用。"
    return {
        "valid": valid, "source_count": len(sources), "transcribed_count": transcribed,
        "brief_ready": isinstance(brief, dict), "draft_count": len(drafts), "usable_draft_count": usable_drafts,
        "output_count": sum(item["status"] == "rendered" for item in outputs),
        "step": step, "instruction": instruction,
    }


def project_summary(project: Path) -> dict[str, Any]:
    project = Path(project).resolve()
    metadata = read_json(project / "project.json", {})
    brief = read_json(project / "brief.json", {})
    config = read_json(project / "config.json", {})
    product = ""
    if isinstance(metadata, dict): product = str(metadata.get("product") or "")
    if not product and isinstance(brief, dict): product = str(brief.get("product_name") or "")
    if not product and isinstance(config, dict): product = str(config.get("product_id") or "")
    created_at = str(metadata.get("created_at") or "") if isinstance(metadata, dict) else ""
    if not created_at and project.exists():
        created_at = datetime.fromtimestamp(project.stat().st_birthtime).astimezone().isoformat(timespec="seconds")
    state = workflow_state(project)
    return {"path": project, "name": project.name, "product": product or "未填寫",
            "created_at": created_at, "step": state["step"], "output_count": state["output_count"]}


def estimate_ai(project: Path, brief: dict[str, Any], source_ids: list[str]) -> dict[str, int]:
    sources = read_json(Path(project) / "sources.json", [])
    allowed = set(source_ids)
    segment_count = character_count = 0
    for source in sources if isinstance(sources, list) else []:
        if not isinstance(source, dict) or str(source.get("id")) not in allowed:
            continue
        rows = read_json(Path(project) / str(source.get("transcript_file", "")), [])
        for row in rows if isinstance(rows, list) else []:
            if isinstance(row, dict) and row.get("needs_review") is not True:
                text = str(row.get("text", "")).strip()
                if text:
                    segment_count += 1
                    character_count += len(text)
    chunks = max(1, math.ceil(segment_count / 40), math.ceil(character_count / 12000)) if segment_count else 0
    requested = int(brief.get("count", 0) or 0)
    requests = chunks * 2 + (math.ceil(requested / 10) if requested else 0)
    tokens = math.ceil(character_count / 1.5) + chunks * 500 + requested * 220
    return {"segment_count": segment_count, "request_count": requests, "token_count": tokens}


def usage_tokens(usage: Any) -> int:
    if isinstance(usage, dict):
        direct = sum(int(value) for key, value in usage.items()
                     if key in {"input_tokens", "output_tokens", "total_tokens"} and isinstance(value, (int, float)))
        if "total_tokens" in usage and isinstance(usage["total_tokens"], (int, float)):
            return int(usage["total_tokens"])
        return direct + sum(usage_tokens(value) for key, value in usage.items()
                            if key not in {"input_tokens", "output_tokens", "total_tokens"})
    if isinstance(usage, list): return sum(usage_tokens(item) for item in usage)
    return 0


def append_history(project: Path, record: dict[str, Any]) -> Path:
    path = Path(project) / "history.jsonl"
    value = {"time": datetime.now().astimezone().isoformat(timespec="seconds"), **record}
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as handle:
        handle.write(json.dumps(value, ensure_ascii=False, separators=(",", ":")) + "\n")
    return path


def notify_system(title: str, message: str) -> bool:
    try:
        if sys.platform == "darwin":
            script = "on run argv\n display notification (item 2 of argv) with title (item 1 of argv) sound name \"Glass\"\nend run"
            result = subprocess.run(["osascript", "-e", script, title, message], capture_output=True, text=True, timeout=10)
        elif sys.platform == "win32":
            script = ("Add-Type -AssemblyName System.Windows.Forms; "
                      "$n=New-Object System.Windows.Forms.NotifyIcon; "
                      "$n.Icon=[System.Drawing.SystemIcons]::Information; $n.Visible=$true; "
                      "$n.BalloonTipTitle=$env:YMB_PCUT_TITLE; $n.BalloonTipText=$env:YMB_PCUT_MESSAGE; "
                      "$n.ShowBalloonTip(4000); Start-Sleep -Seconds 4; $n.Dispose()")
            environment = dict(os.environ, YMB_PCUT_TITLE=str(title), YMB_PCUT_MESSAGE=str(message))
            result = subprocess.run(["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", script],
                                    capture_output=True, text=True, timeout=10, env=environment)
        else:
            return False
        return result.returncode == 0
    except (OSError, subprocess.SubprocessError):
        return False


def notify_macos(title: str, message: str) -> bool:
    """Backward-compatible name used by older integrations."""
    return notify_system(title, message)


def rejection_lines(draft: dict[str, Any]) -> list[str]:
    lines: list[str] = []
    for item in draft.get("rejected_versions", []) if isinstance(draft, dict) else []:
        if not isinstance(item, dict): continue
        label = str(item.get("hypothesis") or item.get("version") or "候選版本")
        lines.append(f"{label}：{item.get('reason_text') or item.get('reason') or '未通過'}")
    if not lines and isinstance(draft, dict) and draft.get("shortfall_reason"):
        lines.append(str(draft["shortfall_reason"]))
    return lines
