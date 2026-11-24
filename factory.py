#!/usr/bin/env python3
"""Small, local-first batch video factory.

The program never uploads media.  It shells out only to locally installed
``whisper``, ``ffmpeg`` and ``ffprobe`` executables, without using a shell.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import os
import random
import re
import shutil
import subprocess
import sys
import tempfile
import uuid
from datetime import datetime
from pathlib import Path
from typing import Any

import workflow_status
import transcript_tools


CTA_SECONDS = 3.0
MINIMUM_FILL_RATIO = 0.70
OUTPUT_FPS = 30
OUTPUT_SAMPLE_RATE = 48000
PREVIEW_KEEP_COUNT = 20
VIDEO_EXTENSIONS = {".mp4", ".mov", ".m4v", ".mkv", ".webm"}
CLAUSE_ENDINGS = ("。", "！", "？", "!", "?", ";", "；", ",", "，", ":", "：")
_OPENCC_CONVERTER: Any = None


class FactoryError(Exception):
    """An error that should be shown to an operator without a traceback."""


def _now_id(prefix: str) -> str:
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    return f"{prefix}-{stamp}-{uuid.uuid4().hex[:16]}"


def _read_json(path: Path) -> Any:
    try:
        with path.open("r", encoding="utf-8") as handle:
            return json.load(handle)
    except FileNotFoundError as exc:
        raise FactoryError(f"找不到檔案：{path}") from exc
    except json.JSONDecodeError as exc:
        raise FactoryError(f"JSON 格式錯誤：{path}（第 {exc.lineno} 行）") from exc


def _write_json(path: Path, data: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f".{path.name}.{uuid.uuid4().hex}.tmp")
    with temporary.open("w", encoding="utf-8") as handle:
        json.dump(data, handle, ensure_ascii=False, indent=2)
        handle.write("\n")
    temporary.replace(path)


def _product_root(value: str, must_exist: bool = True) -> Path:
    root = Path(value).expanduser().resolve()
    if must_exist and not root.is_dir():
        raise FactoryError(f"產品資料夾不存在：{root}")
    return root


def _inside(root: Path, relative: Any, label: str, must_exist: bool = False) -> Path:
    if not isinstance(relative, str) or not relative.strip():
        raise FactoryError(f"{label} 必須是產品資料夾內的相對路徑")
    supplied = Path(relative)
    if supplied.is_absolute():
        raise FactoryError(f"{label} 不可使用絕對路徑：{relative}")
    resolved = (root / supplied).resolve()
    try:
        resolved.relative_to(root)
    except ValueError as exc:
        raise FactoryError(f"{label} 不可離開產品資料夾：{relative}") from exc
    if must_exist and not resolved.is_file():
        raise FactoryError(f"找不到 {label}：{resolved}")
    return resolved


def _relative(root: Path, path: Path) -> str:
    return path.resolve().relative_to(root).as_posix()


def _load_config(root: Path) -> dict[str, Any]:
    config = _read_json(root / "config.json")
    if not isinstance(config, dict):
        raise FactoryError("config.json 必須是一個 JSON object")
    required = {"product_id", "theme", "target_seconds", "count", "cta"}
    missing = sorted(required - config.keys())
    if missing:
        raise FactoryError(f"config.json 缺少欄位：{', '.join(missing)}")
    theme = config.get("theme")
    if not isinstance(theme, dict) or not isinstance(theme.get("keywords"), list):
        raise FactoryError("config.json 的 theme.keywords 必須是字串陣列")
    keywords = theme["keywords"]
    if not keywords or any(not isinstance(item, str) or not item.strip() for item in keywords):
        raise FactoryError("theme.keywords 至少要有一個非空白關鍵字")
    if not isinstance(config["target_seconds"], (int, float)) or not 8 <= config["target_seconds"] <= 180:
        raise FactoryError("target_seconds 必須是 8 到 180 秒")
    if not isinstance(config["count"], int) or not 1 <= config["count"] <= 300:
        raise FactoryError("count 必須是 1 到 300 的整數")
    for field in ("product_id", "cta"):
        if not isinstance(config[field], str) or not config[field].strip():
            raise FactoryError(f"{field} 必須是非空白字串")
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]{0,63}", config["product_id"]):
        raise FactoryError("product_id 只能使用 1–64 個英文字母、數字、底線或連字號，且須以英數字開頭")
    for optional in ("font_file", "music_file"):
        value = config.get(optional)
        if value is not None:
            _inside(root, value, optional, must_exist=True)
    font_family = config.get("font_family")
    if font_family is not None and (not isinstance(font_family, str) or not font_family.strip()):
        raise FactoryError("font_family 必須是非空白字串或 null")
    return config


def _load_sources(root: Path, require_media: bool = False) -> list[dict[str, Any]]:
    sources = _read_json(root / "sources.json")
    if not isinstance(sources, list):
        raise FactoryError("sources.json 必須是陣列")
    seen: set[str] = set()
    checked: list[dict[str, Any]] = []
    for number, source in enumerate(sources, 1):
        if not isinstance(source, dict):
            raise FactoryError(f"sources.json 第 {number} 筆必須是 object")
        for field in ("id", "file", "transcript_file"):
            if not isinstance(source.get(field), str) or not source[field].strip():
                raise FactoryError(f"sources.json 第 {number} 筆缺少有效的 {field}")
        if source["id"] in seen:
            raise FactoryError(f"來源 id 重複：{source['id']}")
        seen.add(source["id"])
        media = _inside(root, source["file"], f"來源 {source['id']} 的 file", require_media)
        if media.suffix.lower() not in VIDEO_EXTENSIONS:
            raise FactoryError(f"來源 {source['id']} 不是支援的影片格式：{media.suffix}")
        _inside(root, source["transcript_file"], f"來源 {source['id']} 的 transcript_file")
        checked.append(dict(source))
    return checked


def init_product(root: Path) -> None:
    root = Path(root).expanduser().resolve()
    forbidden = {Path("/").resolve(), Path.home().resolve(), Path(__file__).resolve().parent}
    if root.resolve() in forbidden:
        raise FactoryError(f"為避免檔案散落，這個位置不能作為產品資料夾：{root}")
    if root.exists() and any(root.iterdir()):
        raise FactoryError(f"為避免覆蓋資料，init 只接受不存在或空白資料夾：{root}")
    root.mkdir(parents=True, exist_ok=True)
    for directory in ("media", "transcripts", "brand", "brand/fonts", "plans", "renders"):
        (root / directory).mkdir(exist_ok=True)
    bundled_font = Path(__file__).resolve().parent / "assets" / "fonts" / "NotoSansCJKtc-Regular.otf"
    bundled_license = Path(__file__).resolve().parent / "assets" / "fonts" / "OFL.txt"
    font_file = None
    font_family = None
    if bundled_font.is_file():
        shutil.copy2(bundled_font, root / "brand" / "fonts" / bundled_font.name)
        font_file = "brand/fonts/NotoSansCJKtc-Regular.otf"
        font_family = "Noto Sans CJK TC"
        if bundled_license.is_file():
            shutil.copy2(bundled_license, root / "brand" / "fonts" / bundled_license.name)
    config = {
        "product_id": "product-demo",
        "theme": {
            "name": "請改成本次廣告主題",
            "keywords": ["請填關鍵字一", "請填關鍵字二"],
        },
        "target_seconds": 30,
        "count": 10,
        "cta": "立即了解更多",
        "font_file": font_file,
        "font_family": font_family,
        "music_file": None,
        "music_volume": 0.10,
        "transcription_model": "small" if sys.platform == "win32" else "large-v3-turbo-mlx",
        "product_terms": [],
        "subtitle_mode": "bottom",
        "subtitle_size": 54,
        "cta_size": 54,
    }
    _write_json(root / "config.json", config)
    _write_json(root / "sources.json", [])
    example = [
        {"start": 12.4, "end": 18.8, "text": "這裡是逐字稿範例，請勿當成正式素材。", "approved": False}
    ]
    _write_json(root / "transcripts" / "EXAMPLE.not-for-production.json", example)
    print(f"已建立產品資料夾：{root}")
    print("下一步：把影片放進 media/，在 sources.json 登記，再執行 transcribe。")


def _require_program(name: str) -> str:
    if name in {"whisper", "mlx_whisper"}:
        app = Path(__file__).resolve().parent
        candidates = ([app / ".venv" / "Scripts" / f"{name}.exe", app / ".venv" / "Scripts" / name]
                      if sys.platform == "win32" else [app / ".venv" / "bin" / name])
        local = next((path for path in candidates if path.is_file()), None)
        if local is not None:
            return str(local)
    if name in {"ffmpeg", "ffprobe"}:
        for prefix in ("/opt/homebrew", "/usr/local"):
            full = Path(prefix) / "opt/ffmpeg-full/bin" / name
            if full.is_file():
                return str(full)
    executable = shutil.which(name)
    if not executable:
        raise FactoryError(f"找不到本機指令 {name}。請先安裝並確認終端機可執行 `{name} --help`。")
    return executable


def _whisper_transcript_segments(raw_segments: list[Any]) -> list[dict[str, Any]]:
    """Create word-safe units using punctuation, Whisper boundaries, then pauses."""
    flattened_words: list[dict[str, Any]] = []
    for segment_index, raw_segment in enumerate(raw_segments):
        if not isinstance(raw_segment, dict):
            continue
        words = raw_segment.get("words")
        if not isinstance(words, list) or not words:
            try:
                start = float(raw_segment["start"])
                end = float(raw_segment["end"])
                text = str(raw_segment["text"]).strip()
            except (KeyError, TypeError, ValueError):
                continue
            if math.isfinite(start) and math.isfinite(end) and start >= 0 and end > start and text:
                flattened_words.append({
                    "start": start, "end": end, "word": text, "indivisible": True,
                    "needs_review": end - start > 15.0,
                })
            continue
        valid_words: list[dict[str, Any]] = []
        for word in words:
            if not isinstance(word, dict):
                continue
            try:
                start = float(word["start"])
                end = float(word["end"])
                text = str(word["word"])
            except (KeyError, TypeError, ValueError):
                continue
            if math.isfinite(start) and math.isfinite(end) and start >= 0 and end > start and text.strip():
                valid_words.append({
                    "start": start, "end": end, "word": text, "indivisible": False,
                    "whisper_segment": segment_index,
                })
        if valid_words:
            valid_words[-1]["whisper_segment_end"] = True
            flattened_words.extend(valid_words)

    chunks: list[dict[str, Any]] = []
    pending: list[dict[str, Any]] = []

    def finish_pending(boundary_reason: str | None = None) -> None:
        if not pending:
            return
        text = "".join(str(item["word"]) for item in pending).strip()
        if text:
            chunk = {
                "start": round(float(pending[0]["start"]), 3),
                "end": round(float(pending[-1]["end"]), 3),
                "text": text,
                "approved": False,
            }
            if boundary_reason:chunk["boundary_reason"] = boundary_reason
            chunks.append(chunk)
        pending.clear()

    for index, word in enumerate(flattened_words):
        if word.get("indivisible"):
            finish_pending("source_segment")
            if word.get("needs_review"):
                chunks.append({
                    "start": round(float(word["start"]), 3),
                    "end": round(float(word["end"]), 3),
                    "text": str(word["word"]).strip(),
                    "approved": False,
                    "needs_review": True,
                    "review_reason": "片段超過 15 秒且缺少 word timestamps；需重新轉錄，未推測文字內部時間",
                })
            else:
                pending.append(word)
                finish_pending("source_segment")
            continue
        pending.append(word)
        duration = float(pending[-1]["end"]) - float(pending[0]["start"])
        text = "".join(str(item["word"]) for item in pending).strip()
        clause_end = text.endswith(CLAUSE_ENDINGS)
        whisper_segment_end = bool(word.get("whisper_segment_end"))
        next_word = flattened_words[index + 1] if index + 1 < len(flattened_words) else None
        pause_after = (
            next_word is not None
            and not next_word.get("indivisible")
            and float(next_word["start"]) - float(word["end"]) >= 0.2
        )
        source_end = next_word is None or next_word.get("indivisible")
        if duration >= 3.0 and (clause_end or whisper_segment_end or pause_after or source_end):
            if clause_end:
                reason = "punctuation"
            elif whisper_segment_end:
                reason = "whisper_segment"
            elif pause_after:
                reason = "pause"
            else:
                reason = "source_end"
            finish_pending(reason)
    finish_pending("source_end")

    # A very short tail is clearer when kept with the preceding subtitle.
    if len(chunks) >= 2 and chunks[-1]["end"] - chunks[-1]["start"] < 3.0:
        tail = chunks.pop()
        previous = chunks[-1]
        if tail["start"] >= previous["end"] and tail["end"] - previous["start"] <= 15.0:
            previous["end"] = tail["end"]
            previous["text"] = (previous["text"] + tail["text"]).strip()
            previous["boundary_reason"] = tail.get("boundary_reason", "source_end")
        else:
            chunks.append(tail)
    for chunk in chunks:
        duration = float(chunk["end"]) - float(chunk["start"])
        if duration > 15.0 and not chunk.get("needs_review"):
            chunk["needs_review"] = True
            chunk["review_reason"] = "15 秒內沒有句末、Whisper 分段邊界或 0.2 秒停頓；保留真實時間並交由人工處理"
    return chunks


def transcription_model_download_required(model: str) -> bool:
    selected = str(model).strip()
    app = Path(__file__).resolve().parent
    if selected in {"small", "medium", "base"}:
        return not (app / "models" / f"{selected}.pt").is_file()
    if selected == "large-v3-turbo-mlx":
        if sys.platform == "win32":
            return True
        cache = Path.home() / ".cache" / "huggingface" / "hub" / "models--mlx-community--whisper-large-v3-turbo"
        turbo_missing = not cache.is_dir() or not any(cache.glob("snapshots/*"))
        # The safety fallback can invoke small automatically, so its possible
        # download must be covered by the same pre-transcription confirmation.
        small_missing = not (app / "models" / "small.pt").is_file()
        return turbo_missing or small_missing
    return True


def _to_traditional_chinese(value: str) -> str:
    global _OPENCC_CONVERTER
    try:
        from opencc import OpenCC
    except ImportError as exc:
        installer = "安裝 Windows.bat" if sys.platform == "win32" else "重新安裝.command"
        raise FactoryError(f"缺少繁體轉換套件；請執行{installer}") from exc
    if _OPENCC_CONVERTER is None:
        _OPENCC_CONVERTER = OpenCC("s2twp")
    return str(_OPENCC_CONVERTER.convert(value))


def _hallucination_reason(text: str) -> str | None:
    compact = re.sub(r"\s+", "", str(text))
    if not compact:
        return "空白輸出"
    if re.search(r"[぀-ヿ]", compact):
        return "非中文輸出"
    chinese = len(re.findall(r"[㐀-鿿]", compact))
    letters = len(re.findall(r"[A-Za-z぀-ヿ]", compact))
    if letters >= 4 and chinese == 0:
        return "非中文輸出"
    if re.search(r"(.)\1{3,}", compact):
        return "單字元重複"
    if re.search(r"(.{2,8})\1{2,}", compact):
        return "短語重複"
    return None


def _transcription_metrics(rows: list[dict[str, Any]], duration_seconds: float) -> dict[str, Any]:
    characters = sum(len(re.sub(r"[^0-9A-Za-z㐀-鿿]+", "", str(row.get("text", "")))) for row in rows)
    minutes = max(float(duration_seconds) / 60.0, 1 / 60)
    return {"effective_characters": characters, "characters_per_minute": round(characters / minutes, 2)}


def _mean_volume_db(ffmpeg: str, media: Path) -> float | None:
    result = subprocess.run([ffmpeg, "-hide_banner", "-nostats", "-i", str(media), "-af", "volumedetect",
                             "-f", "null", "-"], capture_output=True, text=True)
    match = re.search(r"mean_volume:\s*(-?(?:\d+(?:\.\d+)?|inf))\s*dB", (result.stderr or ""), re.I)
    if not match or match.group(1).lower() == "-inf":
        return None
    return float(match.group(1))


def _normalize_quiet_audio(ffmpeg: str, media: Path, destination: Path) -> Path:
    result = subprocess.run([ffmpeg, "-hide_banner", "-loglevel", "error", "-y", "-i", str(media), "-vn", "-ac", "1",
                             "-ar", "16000", "-af", "loudnorm=I=-16:TP=-1.5:LRA=11", str(destination)],
                            capture_output=True, text=True)
    if result.returncode != 0:
        raise FactoryError(f"響度正規化失敗：{(result.stderr or result.stdout)[-800:]}")
    return destination


def transcribe(root: Path, source_ids: list[str] | None = None, force: bool = False,
               model: str | None = None, product_terms: list[str] | None = None,
               progress: Any = None) -> dict[str, Any]:
    root = Path(root).expanduser().resolve()
    config = _load_config(root)
    sources = _load_sources(root, require_media=True)
    if not sources:
        raise FactoryError("sources.json 還沒有來源影片")
    if source_ids is not None:
        if not isinstance(source_ids, list) or not source_ids or any(not isinstance(item, str) or not item.strip() for item in source_ids):
            raise FactoryError("source_ids 必須是非空白來源 id 陣列")
        requested = {item.strip() for item in source_ids}
        unknown = requested - {source["id"] for source in sources}
        if unknown:
            raise FactoryError(f"找不到來源 id：{', '.join(sorted(unknown))}")
        sources = [source for source in sources if source["id"] in requested]
    ffmpeg = _require_program("ffmpeg")
    selected_model = (model or str(config.get("transcription_model", "base"))).strip()
    if not selected_model or not re.fullmatch(r"[A-Za-z0-9._-]+", selected_model):
        raise FactoryError("轉錄模型名稱無效")
    if selected_model not in {"base", "small", "medium", "large-v3-turbo-mlx"}:
        raise FactoryError("轉錄模型必須是 base、small、medium 或 large-v3-turbo-mlx")
    if sys.platform == "win32" and selected_model == "large-v3-turbo-mlx":
        raise FactoryError("Windows 不支援 MLX 轉錄；請在素材頁改選 small 或 medium。")
    whisper = _require_program("mlx_whisper" if selected_model == "large-v3-turbo-mlx" else "whisper")
    # Whisper resolves an already downloaded checkpoint through --model_dir.
    # Keep --model stable so installing a model does not change command semantics.
    model_argument = selected_model
    terms = product_terms if product_terms is not None else config.get("product_terms", [])
    if not isinstance(terms, list) or any(not isinstance(term, str) for term in terms):
        raise FactoryError("產品詞彙必須是字串陣列")
    initial_prompt = "、".join(term.strip() for term in terms if term.strip())
    child_environment = dict(os.environ)
    child_environment["PATH"] = str(Path(ffmpeg).resolve().parent) + os.pathsep + child_environment.get("PATH", "")
    report: dict[str, Any] = {"completed": [], "skipped": [], "failed": [], "needs_review": [],
                              "glossary_replacements": 0, "retranscribed_segments": [], "metrics": []}
    total_sources = len(sources)
    for source_number, source in enumerate(sources, 1):
        if progress:
            progress({"message": f"轉錄第 {source_number} / {total_sources} 支：{source['id']}",
                      "current": source_number, "total": total_sources, "unit": "支"})
        destination = _inside(root, source["transcript_file"], "transcript_file")
        if destination.exists() and not force:
            print(f"略過 {source['id']}：逐字稿已存在（不覆蓋）")
            report["skipped"].append(source["id"])
            continue
        try:
            media = _inside(root, source["file"], "來源影片", must_exist=True)
            with tempfile.TemporaryDirectory(prefix="video-factory-whisper-") as temporary:
                input_media = media
                mean_volume = None
                if selected_model == "large-v3-turbo-mlx":
                    mean_volume = _mean_volume_db(ffmpeg, media)
                    if mean_volume is None or mean_volume < -28.0:
                        input_media = _normalize_quiet_audio(ffmpeg, media, Path(temporary) / f"{media.stem}-normalized.wav")
                    command = [whisper, str(input_media), "--language", "zh", "--model", "mlx-community/whisper-large-v3-turbo",
                               "--output-name", media.stem, "--output-format", "json", "--word-timestamps", "True",
                               "--condition-on-previous-text", "False", "--hallucination-silence-threshold", "1.0",
                               "--output-dir", temporary]
                    if initial_prompt:command.extend(["--initial-prompt", initial_prompt])
                else:
                    command = [
                        whisper, str(media), "--language", "Chinese", "--model", model_argument,
                        "--model_dir", str(Path(__file__).resolve().parent / "models"), "--device", "cpu",
                        "--fp16", "False", "--output_format", "json", "--word_timestamps", "True",
                        "--output_dir", temporary,
                    ]
                    if initial_prompt:command.extend(["--initial_prompt", initial_prompt])
                print(f"本機轉錄：{source['id']}")
                result = subprocess.run(command, capture_output=True, text=True, env=child_environment)
                if result.returncode != 0:
                    detail = (result.stderr or result.stdout).strip()[-1500:]
                    raise FactoryError(f"whisper 轉錄失敗：{detail}")
                produced = Path(temporary) / f"{media.stem}.json"
                raw = _read_json(produced)
                segments = raw.get("segments") if isinstance(raw, dict) else None
                if not isinstance(segments, list):
                    raise FactoryError("whisper 沒有產生 segments")
                retranscribed: list[dict[str, Any]] = []
                if selected_model == "large-v3-turbo-mlx":
                    for index, segment in enumerate(segments):
                        reason = _hallucination_reason(str(segment.get("text", ""))) if isinstance(segment, dict) else "片段格式錯誤"
                        if reason:
                            try:start, end = float(segment["start"]), float(segment["end"])
                            except (KeyError, TypeError, ValueError):continue
                            retranscribed.append({"index": index, "start": start, "end": end, "reason": reason})
                    if retranscribed:
                        fallback = _require_program("whisper")
                        clip_timestamps = ",".join(str(value) for item in retranscribed for value in (item["start"], item["end"]))
                        fallback_command = [fallback, str(input_media), "--language", "Chinese", "--model",
                                            "small", "--model_dir",
                                            str(Path(__file__).resolve().parent / "models"), "--device", "cpu", "--fp16", "False",
                                            "--output_format", "json", "--word_timestamps", "True", "--condition_on_previous_text", "False",
                                            "--hallucination_silence_threshold", "1.0", "--clip_timestamps", clip_timestamps,
                                            "--output_dir", temporary]
                        if initial_prompt:fallback_command.extend(["--initial_prompt", initial_prompt])
                        fallback_result = subprocess.run(fallback_command, capture_output=True, text=True, env=child_environment)
                        if fallback_result.returncode != 0:
                            raise FactoryError(f"small 重轉幻聽片段失敗：{(fallback_result.stderr or fallback_result.stdout)[-1200:]}")
                        fallback_path = Path(temporary) / f"{input_media.stem}.json"
                        fallback_raw = _read_json(fallback_path)
                        fallback_segments = fallback_raw.get("segments") if isinstance(fallback_raw, dict) else None
                        if not isinstance(fallback_segments, list):raise FactoryError("small 沒有產生幻聽片段重轉結果")
                        bad_indexes = {item["index"] for item in retranscribed}
                        segments = [segment for index, segment in enumerate(segments) if index not in bad_indexes]
                        segments.extend(fallback_segments);segments.sort(key=lambda item: float(item.get("start", 0)))
                        report["retranscribed_segments"].append({"source_id": source["id"], "count": len(retranscribed),
                                                                  "segments": retranscribed})
                transcript = _whisper_transcript_segments(segments)
                if not transcript:
                    raise FactoryError("whisper 未產生可用逐字稿")
                for item in transcript:
                    item["text"] = _to_traditional_chinese(str(item.get("text", "")))
                transcript, correction_count = transcript_tools.apply_to_rows(transcript, transcript_tools.load_glossary(root))
                report["glossary_replacements"] += correction_count
                if destination.exists():
                    backup_dir = root / "transcripts" / "backups"
                    backup_dir.mkdir(parents=True, exist_ok=True)
                    backup = backup_dir / f"{destination.stem}-{uuid.uuid4().hex}.json"
                    shutil.copy2(destination, backup)
                _write_json(destination, transcript)
                report["completed"].append(source["id"])
                duration = max((float(item.get("end", 0)) for item in segments if isinstance(item, dict)), default=0.0)
                report["metrics"].append({"source_id": source["id"], "mean_volume_db": mean_volume,
                                          "retranscribed_count": len(retranscribed),
                                          **_transcription_metrics(transcript, duration)})
                review_count = sum(item.get("needs_review") is True for item in transcript if isinstance(item, dict))
                if review_count:
                    report["needs_review"].append({"source_id": source["id"], "count": review_count})
        except (FactoryError, OSError, ValueError, TypeError) as exc:
            report["failed"].append({"source_id": source["id"], "error": str(exc)})
            print(f"轉錄失敗：{source['id']}：{exc}", file=sys.stderr)
    print(
        f"轉錄完成 {len(report['completed'])} 支，略過 {len(report['skipped'])} 支，"
        f"失敗 {len(report['failed'])} 支。新片段皆為 approved: false，請人工核准後再規劃。"
    )
    return report


def _probe_duration(ffprobe: str, media: Path) -> float:
    command = [
        ffprobe, "-v", "error", "-show_entries", "format=duration",
        "-of", "default=noprint_wrappers=1:nokey=1", str(media),
    ]
    result = subprocess.run(command, capture_output=True, text=True)
    if result.returncode != 0:
        detail = (result.stderr or result.stdout).strip()[-800:]
        raise FactoryError(f"ffprobe 無法讀取 {media.name}：{detail}")
    try:
        duration = float(result.stdout.strip())
    except ValueError as exc:
        raise FactoryError(f"ffprobe 無法取得 {media.name} 的片長") from exc
    if not math.isfinite(duration) or duration <= 0:
        raise FactoryError(f"來源影片片長無效：{media.name}")
    return duration


def _approved_candidates(root: Path, sources: list[dict[str, Any]], keywords: list[str]) -> list[dict[str, Any]]:
    candidates: list[dict[str, Any]] = []
    lowered = [keyword.casefold().strip() for keyword in keywords]
    ffprobe = _require_program("ffprobe")
    for source in sources:
        media_path = _inside(root, source["file"], f"來源 {source['id']} 的 file", must_exist=True)
        media_duration = _probe_duration(ffprobe, media_path)
        transcript_path = _inside(root, source["transcript_file"], "transcript_file", must_exist=True)
        transcript = _read_json(transcript_path)
        if not isinstance(transcript, list):
            raise FactoryError(f"逐字稿必須是陣列：{transcript_path}")
        last_end = -1.0
        for number, segment in enumerate(transcript, 1):
            if not isinstance(segment, dict):
                raise FactoryError(f"逐字稿 {transcript_path} 第 {number} 筆不是 object")
            if segment.get("needs_review") is True:
                continue
            if segment.get("approved") is not True:
                continue
            try:
                start = float(segment["start"])
                end = float(segment["end"])
                text = str(segment["text"]).strip()
            except (KeyError, TypeError, ValueError) as exc:
                raise FactoryError(f"逐字稿 {transcript_path} 第 {number} 筆欄位錯誤") from exc
            if not math.isfinite(start) or not math.isfinite(end) or start < 0 or end <= start or not text:
                raise FactoryError(f"逐字稿 {transcript_path} 第 {number} 筆時間或文字無效")
            if end > media_duration + 0.05:
                raise FactoryError(
                    f"逐字稿 {transcript_path} 第 {number} 筆結束時間 {end:g} 秒超過"
                    f"來源影片片長 {media_duration:.3f} 秒"
                )
            if start < last_end:
                raise FactoryError(f"逐字稿 {transcript_path} 的時間碼重疊或未依序排列")
            last_end = end
            folded = text.casefold()
            score = sum(folded.count(keyword) for keyword in lowered)
            if score:
                candidates.append({
                    "source_id": source["id"],
                    "source_file": source["file"],
                    "transcript_file": source["transcript_file"],
                    "start": round(start, 3),
                    "end": round(end, 3),
                    "duration": round(end - start, 3),
                    "text": text,
                    "keyword_score": score,
                })
    candidates.sort(key=lambda item: (-item["keyword_score"], -item["duration"], item["source_id"], item["start"]))
    return candidates


def _make_versions(config: dict[str, Any], candidates: list[dict[str, Any]]) -> tuple[list[dict[str, Any]], list[str]]:
    wanted = config["count"]
    target = float(config["target_seconds"])
    # CTA is an overlay during the final seconds, so it does not add runtime.
    content_target = target
    minimum = content_target * MINIMUM_FILL_RATIO
    seed_material = json.dumps(config, ensure_ascii=False, sort_keys=True).encode("utf-8")
    seed = int(hashlib.sha256(seed_material).hexdigest()[:16], 16)
    rng = random.Random(seed)
    versions: list[dict[str, Any]] = []
    seen: set[tuple[tuple[str, float, float], ...]] = set()
    notes: list[str] = []
    if not candidates:
        return [], ["沒有同時符合關鍵字且 approved: true 的片段。"]
    candidates = [item for item in candidates if item["duration"] <= content_target + 1.0]
    if not candidates:
        return [], ["符合關鍵字的核准片段都比目標片長更長；第一版不會在一句話中間硬切。"]
    attempts = max(60, wanted * 40)
    top_hook_count = min(len(candidates), max(1, min(12, wanted)))
    for attempt in range(attempts):
        if len(versions) >= wanted:
            break
        hook = candidates[attempt % top_hook_count]
        remaining = [item for item in candidates if item is not hook]
        rng.shuffle(remaining)
        remaining.sort(key=lambda item: item["keyword_score"] + rng.random(), reverse=True)
        sequence = [hook]
        duration = hook["duration"]
        for candidate in remaining:
            proposed = duration + candidate["duration"]
            if proposed <= content_target + 1.0:
                sequence.append(candidate)
                duration = proposed
            if duration >= content_target - 1.0:
                break
        if duration < minimum:
            continue
        key = tuple((item["source_id"], item["start"], item["end"]) for item in sequence)
        if key in seen:
            continue
        seen.add(key)
        number = len(versions) + 1
        versions.append({
            "video_id": f"{config['product_id']}-{number:03d}",
            "hook": hook["text"],
            "sequence": sequence,
            "content_seconds": round(duration, 3),
            "target_seconds": target,
            "cta": config["cta"],
            "status": "planned",
        })
    if len(versions) < wanted:
        notes.append(f"要求 {wanted} 支，但只有 {len(versions)} 組達到最低時長且不重複；未以重複內容硬湊。")
    return versions, notes


def plan(root: Path) -> Path:
    config = _load_config(root)
    sources = _load_sources(root, require_media=True)
    if not sources:
        raise FactoryError("sources.json 還沒有來源影片")
    candidates = _approved_candidates(root, sources, config["theme"]["keywords"])
    versions, notes = _make_versions(config, candidates)
    run_id = _now_id("plan")
    for number, version in enumerate(versions, 1):
        version["video_id"] = f"{config['product_id']}-{run_id}-{number:03d}"
    plan_path = root / "plans" / run_id / "plan.json"
    document = {
        "schema_version": 1,
        "plan_id": run_id,
        "created_at": datetime.now().astimezone().isoformat(timespec="seconds"),
        "product_id": config["product_id"],
        "theme": config["theme"],
        "requested_count": config["count"],
        "planned_count": len(versions),
        "settings": {
            "target_seconds": config["target_seconds"],
            "cta": config["cta"],
            "font_file": config.get("font_file"),
            "font_family": config.get("font_family"),
            "music_file": config.get("music_file"),
            "music_volume": config.get("music_volume", 0.10),
        },
        "notes": notes,
        "versions": versions,
    }
    _write_json(plan_path, document)
    print(f"規劃完成：{len(versions)}/{config['count']} 支")
    print(f"計畫檔：{plan_path}")
    for note in notes:
        print(f"注意：{note}")
    return plan_path


def _probe_has_audio(ffprobe: str, media: Path) -> bool:
    command = [ffprobe, "-v", "error", "-select_streams", "a:0", "-show_entries", "stream=index", "-of", "csv=p=0", str(media)]
    result = subprocess.run(command, capture_output=True, text=True)
    if result.returncode != 0:
        raise FactoryError(f"ffprobe 無法讀取 {media.name}：{result.stderr.strip()[-800:]}")
    return bool(result.stdout.strip())


def _ass_time(seconds: float) -> str:
    centiseconds = max(0, int(round(seconds * 100)))
    hours, remainder = divmod(centiseconds, 360000)
    minutes, remainder = divmod(remainder, 6000)
    secs, centis = divmod(remainder, 100)
    return f"{hours}:{minutes:02d}:{secs:02d}.{centis:02d}"


def _ass_text(value: str) -> str:
    escaped = value.replace("\\", "＼").replace("{", "｛").replace("}", "｝")
    # Keep author-provided line boundaries while preventing ASS override tags.
    # Whitespace inside each line is normalized and libass still performs smart
    # wrapping within the configured horizontal safe margins.
    lines = escaped.replace("\r\n", "\n").replace("\r", "\n").split("\n")
    return r"\N".join(" ".join(line.split()) for line in lines)


def _subtitle_chunks(value: str, line_chars: int = 14, max_lines: int = 2) -> list[str]:
    """Wrap at 14 characters and split overflow into two-line cues."""
    text = str(value).replace("\r\n", "\n").replace("\r", "\n")
    if not text.strip():
        return []
    lines: list[str] = []
    for paragraph in text.split("\n"):
        paragraph = " ".join(paragraph.split())
        if not paragraph:
            continue
        tokens = re.findall(r"[A-Za-z0-9][A-Za-z0-9._+/%-]*|.", paragraph)
        current = ""
        for token in tokens:
            if len(token) > line_chars:
                if current:
                    lines.append(current.strip())
                    current = ""
                lines.extend(token[index:index + line_chars] for index in range(0, len(token), line_chars))
                continue
            if not current:
                current = token
            elif len(current) + len(token) <= line_chars:
                current += token
            else:
                lines.append(current.strip())
                current = token
        if current.strip():
            lines.append(current.strip())
    return [r"\N".join(lines[index:index + max_lines])
            for index in range(0, len(lines), max_lines)]


def _write_ass(path: Path, sequence: list[dict[str, Any]], cta: str, font_name: str,
               subtitle_mode: str = "bottom", subtitle_size: int = 54,
               cta_size: int = 54, opening_card: str = "", hook_card_size: int = 72) -> None:
    if subtitle_mode not in {"bottom", "top", "off"}:
        raise FactoryError("字幕模式必須是 bottom、top 或 off")
    if not all(20 <= int(value) <= 120 for value in (subtitle_size, cta_size, hook_card_size)):
        raise FactoryError("字幕、CTA 與開頭大字卡大小必須介於 20 到 120")
    if len(str(opening_card).strip()) > 16:
        raise FactoryError("開頭大字卡不可超過 16 字")
    content_duration = sum(float(item["duration"]) for item in sequence)
    subtitle_alignment = 8 if subtitle_mode == "top" else 2
    subtitle_margin = 300 if subtitle_mode == "top" else 360
    cta_alignment = 2 if subtitle_mode == "top" else 8
    cta_margin = 260
    lines = [
        "[Script Info]",
        "ScriptType: v4.00+",
        "PlayResX: 1080",
        "PlayResY: 1920",
        "WrapStyle: 0",
        "ScaledBorderAndShadow: yes",
        "",
        "[V4+ Styles]",
        "Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding",
        f"Style: Default,{font_name},{int(subtitle_size)},&H00FFFFFF,&H000000FF,&H00101010,&H90000000,-1,0,0,0,100,100,0,0,1,4,1,{subtitle_alignment},120,120,{subtitle_margin},1",
        f"Style: CTA,{font_name},{int(cta_size)},&H00FFFFFF,&H000000FF,&H00303030,&HC0000000,-1,0,0,0,100,100,0,0,3,3,0,{cta_alignment},140,140,{cta_margin},1",
        f"Style: HookCard,{font_name},{int(hook_card_size)},&H00FFFFFF,&H000000FF,&H00101010,&HC0000000,-1,0,0,0,100,100,0,0,3,4,1,8,100,100,180,1",
        "",
        "[Events]",
        "Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text",
    ]
    cursor = 0.0
    for segment in sequence:
        end = cursor + float(segment["duration"])
        chunks = _subtitle_chunks(str(segment.get("text", ""))) if subtitle_mode != "off" else []
        weights = [max(1, len(chunk.replace(r"\N", ""))) for chunk in chunks]
        total_weight = sum(weights)
        cue_start = cursor
        for index, (chunk, weight) in enumerate(zip(chunks, weights)):
            cue_end = end if index == len(chunks) - 1 else cue_start + (end - cursor) * weight / total_weight
            cue_text = _ass_text(chunk.replace(r"\N", "\n"))
            lines.append(f"Dialogue: 0,{_ass_time(cue_start)},{_ass_time(cue_end)},Default,,0,0,0,,{cue_text}")
            cue_start = cue_end
        cursor = end
    cta_start = max(0.0, content_duration - CTA_SECONDS)
    lines.append(f"Dialogue: 1,{_ass_time(cta_start)},{_ass_time(content_duration)},CTA,,0,0,0,,{_ass_text(cta)}")
    if str(opening_card).strip():
        lines.append(f"Dialogue: 2,{_ass_time(0)},{_ass_time(min(3.0, content_duration))},HookCard,,0,0,0,,{_ass_text(str(opening_card).strip())}")
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")


def _ffmpeg_filter_path(path: Path) -> str:
    value = str(path.resolve()).replace("\\", "\\\\")
    for character in (":", "'", "[", "]", ",", ";"):
        value = value.replace(character, f"\\{character}")
    return value


def _filter_temp_parent() -> str | None:
    """Prefer a stable, quote-free temp parent for libavfilter on macOS."""
    private_tmp = Path("/private/tmp")
    if sys.platform == "darwin" and private_tmp.is_dir() and os.access(private_tmp, os.W_OK):
        return str(private_tmp)
    return None


def _ffmpeg_missing_glyphs(stderr: str) -> bool:
    lowered = stderr.casefold()
    return any(
        marker in lowered
        for marker in (
            "failed to find any fallback with glyph",
            "failed to find any fallback font",
            "fontselect: failed to find",
        )
    )


def _layout_filters(input_label: str, prefix: str, output_label: str, layout: str = "blur_fit") -> list[str]:
    """Build a shared 9:16 layout for preview and final rendering."""
    if layout == "center_crop":
        return [
            f"{input_label}setpts=PTS-STARTPTS,scale=1080:1920:force_original_aspect_ratio=increase,"
            f"crop=1080:1920,fps={OUTPUT_FPS},format=yuv420p{output_label}"
        ]
    if layout != "blur_fit":
        raise FactoryError("layout 必須是 blur_fit 或 center_crop")
    return [
        f"{input_label}setpts=PTS-STARTPTS,split=2[{prefix}bgsrc][{prefix}fgsrc]",
        f"[{prefix}bgsrc]scale=270:480:force_original_aspect_ratio=increase,"
        f"crop=270:480,gblur=sigma=12,scale=1080:1920[{prefix}bg]",
        f"[{prefix}fgsrc]scale=1080:1920:force_original_aspect_ratio=decrease[{prefix}fg]",
        f"[{prefix}bg][{prefix}fg]overlay=(W-w)/2:(H-h)/2,fps={OUTPUT_FPS},format=yuv420p{output_label}",
    ]


def preview_frame(root: Path, source_file: str, second: float, layout: str = "blur_fit") -> Path:
    """Render one review frame with exactly the same layout as final output."""
    root = Path(root).expanduser().resolve()
    media = _inside(root, source_file, "source_file", must_exist=True)
    try:
        position = float(second)
    except (TypeError, ValueError) as exc:
        raise FactoryError("preview second 必須是數字") from exc
    if not math.isfinite(position) or position < 0:
        raise FactoryError("preview second 必須是有限的非負數")
    ffmpeg = _require_program("ffmpeg")
    ffprobe = _require_program("ffprobe")
    duration = _probe_duration(ffprobe, media)
    if position >= duration:
        raise FactoryError(f"preview second {position:g} 必須小於來源影片片長 {duration:.3f} 秒")
    previews = root / "previews"
    previews.mkdir(parents=True, exist_ok=True)
    destination = previews / f"preview-{uuid.uuid4().hex}.jpg"
    filters = _layout_filters("[0:v]", "preview", "[vout]", layout)
    command = [
        ffmpeg, "-hide_banner", "-nostdin", "-y", "-filter_complex_threads", "1",
        "-ss", f"{position:.3f}", "-i", str(media),
        "-filter_complex", ";".join(filters), "-map", "[vout]", "-frames:v", "1", "-q:v", "2", str(destination),
    ]
    result = subprocess.run(command, capture_output=True, text=True)
    if result.returncode != 0 or not destination.is_file():
        destination.unlink(missing_ok=True)
        detail = (result.stderr or result.stdout).strip()[-1200:]
        raise FactoryError(f"preview 產生失敗：{detail}")
    old_previews = sorted(previews.glob("preview-*.jpg"), key=lambda path: path.stat().st_mtime, reverse=True)
    for old in old_previews[PREVIEW_KEEP_COUNT:]:
        old.unlink(missing_ok=True)
    return destination


def _latest_plan(root: Path) -> Path:
    plans = sorted((root / "plans").glob("*/plan.json"), key=lambda path: path.stat().st_mtime, reverse=True)
    if not plans:
        raise FactoryError("找不到計畫檔；請先執行 plan")
    return plans[0]


def _approved_keys(root: Path, sources: list[dict[str, Any]]) -> set[tuple[str, str, float, float, str]]:
    """Build an approval snapshot used to reject hand-edited or stale plans."""
    approved: set[tuple[str, str, float, float, str]] = set()
    for source in sources:
        transcript_path = _inside(root, source["transcript_file"], "transcript_file", must_exist=True)
        transcript = _read_json(transcript_path)
        if not isinstance(transcript, list):
            raise FactoryError(f"逐字稿必須是陣列：{transcript_path}")
        for number, segment in enumerate(transcript, 1):
            if not isinstance(segment, dict):
                raise FactoryError(f"逐字稿 {transcript_path} 第 {number} 筆不是 object")
            if segment.get("needs_review") is True:
                continue
            if segment.get("approved") is not True:
                continue
            try:
                start = float(segment["start"])
                end = float(segment["end"])
                text = str(segment["text"]).strip()
                key = (
                    source["id"],
                    source["file"],
                    round(start, 3),
                    round(end, 3),
                    text,
                )
            except (KeyError, TypeError, ValueError) as exc:
                raise FactoryError(f"逐字稿 {transcript_path} 第 {number} 筆欄位錯誤") from exc
            if not math.isfinite(start) or not math.isfinite(end) or start < 0 or end <= start or not text:
                raise FactoryError(f"逐字稿 {transcript_path} 第 {number} 筆時間或文字無效")
            approved.add(key)
    return approved


def render(root: Path, selected_plan: str | None, progress: Any = None) -> Path:
    _load_config(root)
    sources = _load_sources(root, require_media=True)
    approved_keys = _approved_keys(root, sources)
    ffmpeg = _require_program("ffmpeg")
    ffprobe = _require_program("ffprobe")
    plan_path = _inside(root, selected_plan, "plan", must_exist=True) if selected_plan else _latest_plan(root)
    document = _read_json(plan_path)
    versions = document.get("versions") if isinstance(document, dict) else None
    settings = document.get("settings") if isinstance(document, dict) else None
    if not isinstance(versions, list) or not isinstance(settings, dict):
        raise FactoryError(f"計畫檔格式錯誤：{plan_path}")
    if not versions:
        raise FactoryError("計畫內沒有可渲染版本")
    font_file = settings.get("font_file")
    font_path = _inside(root, font_file, "font_file", True) if font_file else None
    configured_family = settings.get("font_family")
    if configured_family is not None and (not isinstance(configured_family, str) or not configured_family.strip()):
        raise FactoryError("計畫中的 font_family 必須是非空白字串或 null")
    if configured_family:
        font_name = configured_family.strip()
    elif font_path and font_path.name == "NotoSansCJKtc-Regular.otf":
        font_name = "Noto Sans CJK TC"
    else:
        font_name = font_path.stem if font_path else "Arial"
    music_file = settings.get("music_file")
    music_path = _inside(root, music_file, "music_file", True) if music_file else None
    layout = settings.get("layout", "blur_fit")
    if layout not in {"blur_fit", "center_crop"}:
        raise FactoryError("計畫中的 layout 必須是 blur_fit 或 center_crop")
    subtitle_mode = settings.get("subtitle_mode", "bottom")
    try:
        subtitle_size = int(settings.get("subtitle_size", 54))
        cta_size = int(settings.get("cta_size", 54))
        hook_card_size = int(settings.get("hook_card_size", 72))
    except (TypeError, ValueError) as exc:
        raise FactoryError("字幕、CTA 與開頭大字卡大小必須是整數") from exc
    try:
        music_volume = float(settings.get("music_volume", 0.10))
    except (TypeError, ValueError) as exc:
        raise FactoryError("music_volume 必須是數字") from exc
    if not 0 <= music_volume <= 1:
        raise FactoryError("music_volume 必須介於 0 和 1")
    run_id = _now_id("render")
    output_dir = root / "renders" / run_id
    output_dir.mkdir(parents=True, exist_ok=False)
    manifest = {
        "schema_version": 1,
        "render_id": run_id,
        "created_at": datetime.now().astimezone().isoformat(timespec="seconds"),
        "plan_file": _relative(root, plan_path),
        "settings": settings,
        "output_spec": {
            "container": "mp4",
            "video": {"codec": "h264", "width": 1080, "height": 1920, "pixel_format": "yuv420p", "fps": 30},
            "audio": {"codec": "aac", "sample_rate_hz": 48000, "channels": 2, "bitrate": "192k"},
            "audio_processing": {
                "per_clip_loudness": "EBU R128 single-pass I=-16 LUFS, TP=-1.5 dBTP, LRA=11",
                "audio_cut_fades_seconds_max": 0.01,
                "music_mix": "configured volume, peak limiter 0.95",
            },
            "subtitle_layout": {
                "format": "none" if subtitle_mode == "off" else "ASS burned-in",
                "content_alignment": subtitle_mode,
                "subtitle_size": subtitle_size,
                "cta_size": cta_size,
                "hook_card_size": hook_card_size,
                "characters_per_line": 14,
                "maximum_lines_per_event": 2,
                "scope": "generic 9:16 safe margins; platform overlays vary",
            },
            "layout": layout,
        },
        "videos": [],
        "note": "來源影片未修改；Logo 尚未納入此最小版本。",
    }
    manifest_path = output_dir / "manifest.json"
    duration_cache: dict[Path, float] = {}
    seen_video_ids: set[str] = set()
    for render_number, version in enumerate(versions, 1):
        if progress:
            progress({"message": f"渲染第 {render_number} / {len(versions)} 支",
                      "current": render_number, "total": len(versions), "unit": "支"})
        version_object = version if isinstance(version, dict) else {}
        record = {
            "video_id": version_object.get("video_id"),
            "export_id": f"{run_id}-{render_number:03d}",
            "ai": version_object.get("ai"),
            "status": "rendering",
            "review_status": "pending",
            "hook": version_object.get("hook"),
            "opening_card": version_object.get("opening_card"),
            "cta": version_object.get("cta"),
            "sequence": version_object.get("sequence"),
            "timeline": None,
            "actual_seconds": None,
            "output_file": None,
            "preview_file": None,
            "error": None,
        }
        manifest["videos"].append(record)
        _write_json(manifest_path, manifest)
        try:
            if not isinstance(version, dict):
                raise FactoryError("version 格式錯誤")
            if not isinstance(version.get("video_id"), str) or not version["video_id"].strip():
                raise FactoryError("video_id 必須是非空白字串")
            video_id = version["video_id"].strip()
            if video_id in seen_video_ids:
                raise FactoryError(f"video_id 在計畫內重複：{video_id}")
            seen_video_ids.add(video_id)
            sequence = version.get("sequence")
            if not isinstance(sequence, list) or not sequence:
                raise FactoryError("sequence 為空")
            media_paths = []
            media_has_audio = []
            normalized_sequence = []
            for item in sequence:
                if not isinstance(item, dict):
                    raise FactoryError("sequence 片段格式錯誤")
                media = _inside(root, item.get("source_file"), "source_file", True)
                try:
                    start = float(item["start"])
                    end = float(item["end"])
                except (KeyError, TypeError, ValueError) as exc:
                    raise FactoryError("sequence 片段時間格式錯誤") from exc
                if not math.isfinite(start) or not math.isfinite(end) or start < 0 or end <= start:
                    raise FactoryError("sequence 片段時間無效")
                media_duration = duration_cache.get(media)
                if media_duration is None:
                    media_duration = _probe_duration(ffprobe, media)
                    duration_cache[media] = media_duration
                if end > media_duration + 0.05:
                    raise FactoryError(
                        f"sequence 片段結束時間 {end:g} 秒超過來源影片片長 {media_duration:.3f} 秒"
                    )
                approval_key = (
                    str(item.get("source_id", "")),
                    str(item.get("source_file", "")),
                    round(start, 3),
                    round(end, 3),
                    str(item.get("text", "")).strip(),
                )
                if approval_key not in approved_keys:
                    raise FactoryError(
                        f"片段目前不是 approved: true，或 plan 已被修改：{item.get('source_id')} "
                        f"{item.get('start')}–{item.get('end')}"
                    )
                media_paths.append(media)
                media_has_audio.append(_probe_has_audio(ffprobe, media))
                normalized = dict(item)
                normalized["start"] = round(start, 3)
                normalized["end"] = round(end, 3)
                source_duration = end - start
                normalized["source_duration"] = round(source_duration, 6)
                normalized_sequence.append(normalized)
            cumulative_source = 0.0
            previous_end_frame = 0
            for normalized in normalized_sequence:
                cumulative_source += float(normalized["source_duration"])
                ideal_end_frame = int(math.floor(cumulative_source * OUTPUT_FPS + 0.5))
                # An individually selected non-empty clip must remain visible.
                # If several sub-frame clips are present this can move the final
                # timeline past the rounded aggregate, which is unavoidable
                # without dropping a selected clip entirely.
                end_frame = max(previous_end_frame + 1, ideal_end_frame)
                frame_count = end_frame - previous_end_frame
                normalized["frame_count"] = frame_count
                normalized["sample_count"] = frame_count * (OUTPUT_SAMPLE_RATE // OUTPUT_FPS)
                normalized["timeline_start"] = round(previous_end_frame / OUTPUT_FPS, 6)
                normalized["timeline_end"] = round(end_frame / OUTPUT_FPS, 6)
                normalized["duration"] = round(frame_count / OUTPUT_FPS, 6)
                previous_end_frame = end_frame
            sequence = normalized_sequence
            record["sequence"] = [
                {**original, "duration": normalized["duration"]}
                for original, normalized in zip(version["sequence"], sequence)
            ]
            record["timeline"] = sequence
            record["actual_seconds"] = round(sum(float(item["duration"]) for item in sequence), 3)
            safe_id = re.sub(r"[^A-Za-z0-9._-]+", "-", video_id).strip("-._")[:60] or "video"
            id_hash = hashlib.sha256(video_id.encode("utf-8")).hexdigest()[:12]
            safe_filename = f"{safe_id}-{id_hash}-{run_id}-{render_number:03d}"
            ass_path = output_dir / f"{safe_filename}.ass"
            _write_ass(ass_path, sequence, str(version.get("cta", "")), font_name,
                       subtitle_mode=subtitle_mode, subtitle_size=subtitle_size,
                       cta_size=cta_size, opening_card=str(version.get("opening_card", "")),
                       hook_card_size=hook_card_size)
            # libavfilter's nested quoting cannot represent every macOS path
            # reliably (notably a literal apostrophe). Keep the review copy in
            # the product folder, but feed FFmpeg an ASCII-only staging path.
            with tempfile.TemporaryDirectory(
                prefix="video-factory-filter-", dir=_filter_temp_parent()
            ) as filter_staging_value:
                filter_staging = Path(filter_staging_value)
                staged_ass = filter_staging / "subtitles.ass"
                shutil.copy2(ass_path, staged_ass)
                staged_font_dir = None
                if font_path:
                    staged_font_dir = filter_staging / "fonts"
                    staged_font_dir.mkdir()
                    shutil.copy2(font_path, staged_font_dir / font_path.name)
                command = [ffmpeg, "-hide_banner", "-nostdin", "-y", "-filter_complex_threads", "1"]
                for media, item in zip(media_paths, sequence):
                    command.extend([
                        "-ss", f"{float(item['start']):.3f}",
                        "-t", f"{float(item['source_duration']):.6f}",
                        "-i", str(media),
                    ])
                if music_path:
                    command.extend(["-stream_loop", "-1", "-i", str(music_path)])
                filters = []
                video_labels = []
                audio_labels = []
                for index, item in enumerate(sequence):
                    effective_duration = float(item["duration"])
                    fade_duration = min(0.01, effective_duration / 4)
                    fade_out_start = max(0.0, effective_duration - fade_duration)
                    filters.extend(_layout_filters(f"[{index}:v]", f"clip{index}", f"[vbase{index}]", layout))
                    filters.append(
                        f"[vbase{index}]tpad=stop_mode=clone:stop_duration={effective_duration:.6f},"
                        f"trim=end_frame={item['frame_count']},setpts=PTS-STARTPTS[v{index}]"
                    )
                    if media_has_audio[index]:
                        filters.append(
                            f"[{index}:a]asetpts=PTS-STARTPTS,"
                            f"aresample={OUTPUT_SAMPLE_RATE},aformat=sample_fmts=fltp:channel_layouts=stereo,"
                            "loudnorm=I=-16:TP=-1.5:LRA=11,"
                            f"aresample={OUTPUT_SAMPLE_RATE},aformat=sample_fmts=fltp:channel_layouts=stereo,"
                            f"apad,atrim=end_sample={item['sample_count']},asetpts=PTS-STARTPTS,"
                            f"afade=t=in:st=0:d={fade_duration:.6f},"
                            f"afade=t=out:st={fade_out_start:.6f}:d={fade_duration:.6f}[a{index}]"
                        )
                    else:
                        filters.append(
                            f"anullsrc=r={OUTPUT_SAMPLE_RATE}:cl=stereo,"
                            f"atrim=end_sample={item['sample_count']},asetpts=PTS-STARTPTS[a{index}]"
                        )
                    video_labels.append(f"[v{index}]")
                    audio_labels.append(f"[a{index}]")
                filters.append("".join(sum(zip(video_labels, audio_labels), ())) + f"concat=n={len(sequence)}:v=1:a=1[vcat][acat]")
                ass_options = f"filename='{_ffmpeg_filter_path(staged_ass)}'"
                if staged_font_dir:
                    ass_options += f":fontsdir='{_ffmpeg_filter_path(staged_font_dir)}'"
                filters.append(f"[vcat]ass={ass_options}[vout]")
                audio_map = "[acat]"
                if music_path:
                    music_index = len(sequence)
                    duration = sum(float(item["duration"]) for item in sequence)
                    filters.append(f"[{music_index}:a]atrim=duration={duration},asetpts=PTS-STARTPTS,volume={music_volume}[music]")
                    filters.append("[acat][music]amix=inputs=2:duration=first:dropout_transition=2:normalize=0,alimiter=limit=0.95[aout]")
                    audio_map = "[aout]"
                output_path = output_dir / f"{safe_filename}.mp4"
                command.extend([
                    "-filter_complex", ";".join(filters),
                    "-map", "[vout]", "-map", audio_map,
                    "-c:v", "libx264", "-threads", "2", "-preset", "medium", "-crf", "20",
                    "-pix_fmt", "yuv420p", "-r", "30",
                    "-c:a", "aac", "-ar", str(OUTPUT_SAMPLE_RATE), "-ac", "2", "-b:a", "192k", "-movflags", "+faststart",
                    str(output_path),
                ])
                print(f"渲染：{version['video_id']}")
                result = subprocess.run(command, capture_output=True, text=True)
            if result.returncode != 0:
                output_path.unlink(missing_ok=True)
                detail = (result.stderr or result.stdout).strip()[-1800:]
                raise FactoryError(f"ffmpeg 失敗：{detail}")
            if _ffmpeg_missing_glyphs(result.stderr or ""):
                output_path.unlink(missing_ok=True)
                detail = (result.stderr or "").strip()[-1800:]
                raise FactoryError(f"字幕字體缺少必要字形，已停止此成品：{detail}")
            preview_path = output_dir / f"{safe_filename}.preview.jpg"
            preview_result = subprocess.run([
                ffmpeg, "-hide_banner", "-nostdin", "-y", "-i", str(output_path),
                "-frames:v", "1", "-q:v", "2", str(preview_path),
            ], capture_output=True, text=True)
            if preview_result.returncode != 0 or not preview_path.is_file():
                preview_path.unlink(missing_ok=True)
                detail = (preview_result.stderr or preview_result.stdout).strip()[-1200:]
                raise FactoryError(f"preview 產生失敗：{detail}")
            record["status"] = "rendered"
            record["output_file"] = _relative(root, output_path)
            record["preview_file"] = _relative(root, preview_path)
        except (FactoryError, KeyError, OSError, TypeError, ValueError) as exc:
            record["status"] = "failed"
            record["error"] = str(exc)
            print(f"失敗：{record['video_id']}：{exc}", file=sys.stderr)
        _write_json(manifest_path, manifest)
    successes = sum(item["status"] == "rendered" for item in manifest["videos"])
    failures = len(manifest["videos"]) - successes
    workflow_status.append_history(root, {
        "operation": "render",
        "condition_summary": {"plan_file": _relative(root, plan_path), "layout": layout,
                              "subtitle_mode": subtitle_mode},
        "requested_count": len(versions), "output_count": successes,
        "request_count": 0, "token_count": 0, "failed_count": failures,
        "manifest_file": _relative(root, manifest_path),
    })
    print(f"渲染完成：成功 {successes}，失敗 {failures}")
    print(f"紀錄檔：{manifest_path}")
    if failures:
        raise FactoryError(f"有 {failures} 支影片渲染失敗；請查看 manifest.json 的 error 欄位")
    return manifest_path


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="公司既有影片的本機短影音批次工具")
    subparsers = parser.add_subparsers(dest="command", required=True)
    for name, help_text in (
        ("init", "建立一個產品資料夾範本"),
        ("transcribe", "用本機 whisper 轉錄 sources.json 內尚未轉錄的影片"),
        ("plan", "只用已核准逐字稿，建立不重複的影片組合"),
    ):
        command = subparsers.add_parser(name, help=help_text)
        command.add_argument("product_dir", help="產品資料夾")
    render_parser = subparsers.add_parser("render", help="以本機 FFmpeg 渲染最新計畫")
    render_parser.add_argument("product_dir", help="產品資料夾")
    render_parser.add_argument("--plan", help="指定產品資料夾內的 plan.json 相對路徑；預設使用最新計畫")
    return parser


def main() -> int:
    args = build_parser().parse_args()
    try:
        root = _product_root(args.product_dir, must_exist=args.command != "init")
        if args.command == "init":
            init_product(root)
        elif args.command == "transcribe":
            transcribe(root)
        elif args.command == "plan":
            plan(root)
        elif args.command == "render":
            render(root, args.plan)
        return 0
    except (FactoryError, OSError) as exc:
        print(f"錯誤：{exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
