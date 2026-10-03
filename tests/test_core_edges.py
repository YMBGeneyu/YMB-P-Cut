from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock


FACTORY_DIR = Path(__file__).resolve().parents[1]
FACTORY = FACTORY_DIR / "factory.py"
sys.path.insert(0, str(FACTORY_DIR))
import factory as factory_module  # noqa: E402
FFMPEG_DIR = Path("/opt/homebrew/opt/ffmpeg-full/bin")
FFMPEG = FFMPEG_DIR / "ffmpeg"


class CoreEdgeTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temporary = tempfile.TemporaryDirectory(prefix="video-factory-edge-")
        self.root = Path(self.temporary.name) / "中文 product's files"
        self.environment = dict(os.environ)
        self.environment["PATH"] = str(FFMPEG_DIR) + os.pathsep + self.environment.get("PATH", "")
        self.run_factory("init", str(self.root))

    def tearDown(self) -> None:
        self.temporary.cleanup()

    def run_factory(self, *arguments: str, expected: int = 0) -> subprocess.CompletedProcess[str]:
        result = subprocess.run(
            [sys.executable, str(FACTORY), *arguments],
            capture_output=True,
            text=True,
            env=self.environment,
        )
        self.assertEqual(result.returncode, expected, msg=f"stdout:\n{result.stdout}\nstderr:\n{result.stderr}")
        return result

    def write_json(self, relative: str, value: object) -> None:
        path = self.root / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(value, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    def make_video(self, relative: str, duration: float = 8.0) -> None:
        target = self.root / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        subprocess.run(
            [
                str(FFMPEG), "-hide_banner", "-loglevel", "error", "-y",
                "-f", "lavfi", "-i", f"color=c=navy:s=320x240:r=30:d={duration}",
                "-f", "lavfi", "-i", f"sine=frequency=440:duration={duration}",
                "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac", "-shortest", str(target),
            ],
            check=True,
            capture_output=True,
            text=True,
        )

    def configure_one_source(self, transcript: list[dict[str, object]], media: str = "media/中文 clip's file.mp4") -> None:
        self.write_json(
            "sources.json",
            [{"id": "edge", "file": media, "transcript_file": "transcripts/中文 transcript's file.json"}],
        )
        self.write_json("transcripts/中文 transcript's file.json", transcript)
        config = json.loads((self.root / "config.json").read_text(encoding="utf-8"))
        config.update({
            "product_id": "edge-product",
            "theme": {"name": "保存", "keywords": ["保存"]},
            "target_seconds": 8,
            "count": 1,
            "cta": "立即保存",
        })
        self.write_json("config.json", config)

    def test_chinese_spaces_and_single_quotes_render(self) -> None:
        media = "media/中文 clip's file.mp4"
        self.make_video(media)
        self.configure_one_source([{"start": 0, "end": 8, "text": "請妥善保存", "approved": True}], media)
        self.run_factory("plan", str(self.root))
        self.run_factory("render", str(self.root))
        manifest_path = max(self.root.glob("renders/*/manifest.json"), key=lambda path: path.stat().st_mtime)
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        self.assertEqual(manifest["videos"][0]["status"], "rendered")
        self.assertTrue((self.root / manifest["videos"][0]["output_file"]).is_file())

    def test_nonfinite_transcript_time_is_rejected(self) -> None:
        self.make_video("media/中文 clip's file.mp4")
        self.configure_one_source([{"start": float("nan"), "end": 3, "text": "保存", "approved": True}])
        result = self.run_factory("plan", str(self.root), expected=2)
        self.assertIn("時間或文字無效", result.stderr)
        self.assertFalse(any(self.root.glob("plans/*/plan.json")))

    def test_transcript_past_media_duration_is_rejected(self) -> None:
        self.make_video("media/中文 clip's file.mp4", duration=2.0)
        self.configure_one_source([{"start": 0, "end": 9, "text": "保存", "approved": True}])
        result = self.run_factory("plan", str(self.root), expected=2)
        self.assertIn("超過來源影片片長", result.stderr)
        self.assertFalse(any(self.root.glob("plans/*/plan.json")))

    def test_corrupt_video_is_rejected_before_plan_is_written(self) -> None:
        media = self.root / "media/中文 clip's file.mp4"
        media.parent.mkdir(parents=True, exist_ok=True)
        media.write_bytes(b"not a video")
        self.configure_one_source([{"start": 0, "end": 1, "text": "保存", "approved": True}])
        result = self.run_factory("plan", str(self.root), expected=2)
        self.assertIn("ffprobe 無法讀取", result.stderr)
        self.assertFalse(any(self.root.glob("plans/*/plan.json")))

    def test_render_failure_writes_manifest_error(self) -> None:
        media = "media/中文 clip's file.mp4"
        self.make_video(media)
        transcript = [{"start": 0, "end": 8, "text": "請妥善保存", "approved": True}]
        self.configure_one_source(transcript, media)
        self.run_factory("plan", str(self.root))
        plan_path = max(self.root.glob("plans/*/plan.json"), key=lambda path: path.stat().st_mtime)
        plan = json.loads(plan_path.read_text(encoding="utf-8"))
        plan["versions"][0]["sequence"][0]["start"] = "bad-time"
        self.write_json(str(plan_path.relative_to(self.root)), plan)
        result = self.run_factory("render", str(self.root), "--plan", str(plan_path.relative_to(self.root)), expected=2)
        self.assertIn("渲染失敗", result.stderr)
        manifest_path = max(self.root.glob("renders/*/manifest.json"), key=lambda path: path.stat().st_mtime)
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        self.assertEqual(manifest["videos"][0]["status"], "failed")
        self.assertTrue(manifest["videos"][0]["error"])
        self.assertIsNone(manifest["videos"][0]["output_file"])

    def test_staging_copy_failure_is_recorded_and_cleaned(self) -> None:
        media = "media/中文 clip's file.mp4"
        self.make_video(media)
        self.configure_one_source(
            [{"start": 0, "end": 8, "text": "請妥善保存", "approved": True}], media
        )
        self.run_factory("plan", str(self.root))
        temp_parent = Path(factory_module._filter_temp_parent() or tempfile.gettempdir())
        before = set(temp_parent.glob("video-factory-filter-*"))
        with mock.patch.object(factory_module.shutil, "copy2", side_effect=OSError("simulated copy failure")):
            with mock.patch.object(
                sys, "argv", [str(FACTORY), "render", str(self.root.resolve())]
            ):
                exit_code = factory_module.main()
        self.assertEqual(exit_code, 2)
        after = set(temp_parent.glob("video-factory-filter-*"))
        self.assertEqual(after, before)
        manifest_path = max(self.root.glob("renders/*/manifest.json"), key=lambda path: path.stat().st_mtime)
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        self.assertEqual(manifest["videos"][0]["status"], "failed")
        self.assertIn("simulated copy failure", manifest["videos"][0]["error"])
        self.assertIsNone(manifest["videos"][0]["output_file"])


if __name__ == "__main__":
    unittest.main()
