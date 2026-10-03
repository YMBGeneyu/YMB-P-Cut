from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path


FACTORY_DIR = Path(__file__).resolve().parents[1]
FACTORY = FACTORY_DIR / "factory.py"
sys.path.insert(0, str(FACTORY_DIR))
import factory as factory_module  # noqa: E402
FFMPEG_DIR = Path("/opt/homebrew/opt/ffmpeg-full/bin")
FFMPEG = FFMPEG_DIR / "ffmpeg"
FFPROBE = FFMPEG_DIR / "ffprobe"


class FactoryIntegrationTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temporary = tempfile.TemporaryDirectory(prefix="video-factory-test-")
        self.root = Path(self.temporary.name) / "product"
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

    def make_video(self, relative: str, with_audio: bool) -> None:
        target = self.root / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        command = [
            str(FFMPEG), "-hide_banner", "-loglevel", "error", "-y",
            "-f", "lavfi", "-i", "color=c=0x345678:s=640x360:r=30:d=12",
        ]
        if with_audio:
            command.extend(["-f", "lavfi", "-i", "sine=frequency=440:sample_rate=48000:duration=12"])
        command.extend(["-c:v", "libx264", "-pix_fmt", "yuv420p"])
        if with_audio:
            command.extend(["-c:a", "aac", "-shortest"])
        else:
            command.extend(["-an"])
        command.append(str(target))
        subprocess.run(command, check=True, capture_output=True, text=True)

    def make_music(self, relative: str) -> None:
        target = self.root / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        subprocess.run(
            [
                str(FFMPEG), "-hide_banner", "-loglevel", "error", "-y",
                "-f", "lavfi", "-i", "sine=frequency=220:sample_rate=48000:duration=12",
                "-c:a", "pcm_s16le", str(target),
            ],
            check=True,
            capture_output=True,
            text=True,
        )

    def prepare_sources(self) -> None:
        self.make_video("media/with-audio.mp4", with_audio=True)
        self.make_video("media/without-audio.mp4", with_audio=False)
        self.make_music("brand/music.wav")
        self.write_json(
            "sources.json",
            [
                {"id": "source-a", "file": "media/with-audio.mp4", "transcript_file": "transcripts/a.json"},
                {"id": "source-b", "file": "media/without-audio.mp4", "transcript_file": "transcripts/b.json"},
            ],
        )
        self.write_json(
            "transcripts/a.json",
            [
                {"start": 0.0, "end": 2.0, "text": "保存方式第一段", "approved": True},
                {"start": 2.0, "end": 4.0, "text": "保存方式第二段", "approved": True},
                {"start": 4.0, "end": 6.0, "text": "保存方式第三段", "approved": True},
            ],
        )
        self.write_json(
            "transcripts/b.json",
            [
                {"start": 0.0, "end": 2.0, "text": "保存方式第四段", "approved": True},
                {"start": 2.0, "end": 4.0, "text": "保存方式第五段", "approved": True},
                {"start": 4.0, "end": 6.0, "text": "未核准片段", "approved": False},
            ],
        )
        config = json.loads((self.root / "config.json").read_text(encoding="utf-8"))
        config.update(
            {
                "product_id": "test-product",
                "theme": {"name": "保存", "keywords": ["保存"]},
                "target_seconds": 8,
                "count": 3,
                "cta": "查看詳細資訊",
                "music_file": "brand/music.wav",
                "music_volume": 0.1,
            }
        )
        self.write_json("config.json", config)

    def test_plan_and_render_audio_and_silent_sources(self) -> None:
        self.prepare_sources()
        config = json.loads((self.root / "config.json").read_text(encoding="utf-8"))
        self.assertEqual(config["font_file"], "brand/fonts/NotoSansCJKtc-Regular.otf")
        self.assertEqual(config["font_family"], "Noto Sans CJK TC")
        self.assertTrue((self.root / config["font_file"]).is_file())
        self.run_factory("plan", str(self.root))
        plan_path = max(self.root.glob("plans/*/plan.json"), key=lambda path: path.stat().st_mtime)
        plan = json.loads(plan_path.read_text(encoding="utf-8"))
        self.assertEqual(plan["planned_count"], 3)
        sequences = [
            tuple((clip["source_id"], clip["start"], clip["end"]) for clip in video["sequence"])
            for video in plan["versions"]
        ]
        self.assertEqual(len(sequences), len(set(sequences)))
        self.assertTrue(any(any(clip["source_id"] == "source-b" for clip in video["sequence"]) for video in plan["versions"]))

        self.run_factory("render", str(self.root))
        manifest_path = max(self.root.glob("renders/*/manifest.json"), key=lambda path: path.stat().st_mtime)
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        self.assertEqual([item["status"] for item in manifest["videos"]], ["rendered"] * 3)
        for planned, item in zip(plan["versions"], manifest["videos"]):
            self.assertEqual(item["sequence"], planned["sequence"])
            self.assertGreaterEqual(item["actual_seconds"], 5.6)
            output = self.root / item["output_file"]
            self.assertTrue(output.is_file())
            subtitle_file = output.with_suffix(".ass")
            subtitle_text = subtitle_file.read_text(encoding="utf-8")
            self.assertIn("Noto Sans CJK TC", subtitle_text)
            self.assertIn("查看詳細資訊", subtitle_text)
            self.assertIn("保存方式", subtitle_text)
            probe = subprocess.run(
                [
                    str(FFPROBE), "-v", "error", "-show_entries",
                    "stream=codec_type,width,height:format=duration", "-of", "json", str(output),
                ],
                check=True,
                capture_output=True,
                text=True,
            )
            metadata = json.loads(probe.stdout)
            streams = metadata["streams"]
            video = next(stream for stream in streams if stream["codec_type"] == "video")
            self.assertEqual((video["width"], video["height"]), (1080, 1920))
            self.assertTrue(any(stream["codec_type"] == "audio" for stream in streams))
            self.assertAlmostEqual(float(metadata["format"]["duration"]), item["actual_seconds"], delta=0.3)

    def test_render_rejects_revoked_approval_and_returns_failure(self) -> None:
        self.prepare_sources()
        self.run_factory("plan", str(self.root))
        transcript = json.loads((self.root / "transcripts/a.json").read_text(encoding="utf-8"))
        for segment in transcript:
            segment["approved"] = False
        self.write_json("transcripts/a.json", transcript)
        result = self.run_factory("render", str(self.root), expected=2)
        self.assertIn("渲染失敗", result.stderr)
        manifest_path = max(self.root.glob("renders/*/manifest.json"), key=lambda path: path.stat().st_mtime)
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        self.assertTrue(any(item["status"] == "failed" for item in manifest["videos"]))
        self.assertTrue(any("approved" in (item["error"] or "") for item in manifest["videos"]))

    def test_plan_reports_insufficient_material_without_duplicates(self) -> None:
        self.make_video("media/one.mp4", with_audio=True)
        self.write_json(
            "sources.json",
            [{"id": "one", "file": "media/one.mp4", "transcript_file": "transcripts/one.json"}],
        )
        self.write_json(
            "transcripts/one.json",
            [{"start": 0.0, "end": 2.0, "text": "保存方式", "approved": True}],
        )
        config = json.loads((self.root / "config.json").read_text(encoding="utf-8"))
        config.update({"product_id": "one-product", "target_seconds": 8, "count": 10})
        config["theme"] = {"name": "保存", "keywords": ["保存"]}
        self.write_json("config.json", config)
        self.run_factory("plan", str(self.root))
        plan_path = max(self.root.glob("plans/*/plan.json"), key=lambda path: path.stat().st_mtime)
        plan = json.loads(plan_path.read_text(encoding="utf-8"))
        self.assertEqual(plan["planned_count"], 0)
        self.assertTrue(plan["notes"])

    def test_word_timestamps_are_split_without_inventing_timecodes(self) -> None:
        words = []
        for index, word in enumerate(["保存", "方式", "很", "重要", "。", "開封", "以後", "請", "密封", "保存", "。", "食用", "前", "請", "閱讀", "標示", "。"]):
            words.append({"word": word, "start": index * 0.55, "end": (index + 1) * 0.55})
        result = factory_module._whisper_transcript_segments(
            [{"start": 0.0, "end": len(words) * 0.55, "text": "ignored", "words": words}]
        )
        self.assertGreaterEqual(len(result), 2)
        self.assertEqual(result[0]["start"], words[0]["start"])
        self.assertEqual(result[-1]["end"], round(words[-1]["end"], 3))
        self.assertTrue(all(item["approved"] is False for item in result))
        self.assertEqual("".join(item["text"] for item in result), "".join(item["word"] for item in words))

    def test_comma_boundary_does_not_split_a_chinese_word(self) -> None:
        tokens = ["這", "是", "產品", "包", "裝", "，", "請", "查看", "包", "裝", "上的", "資訊", "，"]
        words = [
            {"word": token, "start": index * 0.55, "end": (index + 1) * 0.55}
            for index, token in enumerate(tokens)
        ]
        result = factory_module._whisper_transcript_segments(
            [{"start": 0.0, "end": len(words) * 0.55, "text": "ignored", "words": words}]
        )
        self.assertEqual([item["text"] for item in result], ["這是產品包裝，", "請查看包裝上的資訊，"])
        self.assertFalse(any(item["text"].endswith("包") for item in result))

    def test_missing_glyph_warning_is_treated_as_failure(self) -> None:
        self.assertTrue(factory_module._ffmpeg_missing_glyphs("fontselect: failed to find any fallback with glyph 0x4E2D"))
        self.assertFalse(factory_module._ffmpeg_missing_glyphs("fontselect: (Noto Sans CJK TC, 400, 0) -> NotoSansCJKtc-Regular"))


if __name__ == "__main__":
    unittest.main()
