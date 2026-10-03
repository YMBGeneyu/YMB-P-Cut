from __future__ import annotations

import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path


FACTORY_DIR = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(FACTORY_DIR))
import factory  # noqa: E402


class RenderIntegrityTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temporary = tempfile.TemporaryDirectory(prefix="video-factory-render-integrity-")
        self.root = (Path(self.temporary.name) / "product").resolve()
        factory.init_product(self.root)
        self.ffmpeg = factory._require_program("ffmpeg")
        self.ffprobe = factory._require_program("ffprobe")
        self.media = self.root / "media/source.mp4"
        subprocess.run([
            self.ffmpeg, "-hide_banner", "-loglevel", "error", "-y",
            "-f", "lavfi", "-i", "color=c=navy:s=640x360:r=30:d=8",
            "-f", "lavfi", "-i", "sine=frequency=440:sample_rate=48000:duration=8",
            "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac", "-shortest", str(self.media),
        ], check=True, capture_output=True, text=True)
        self.music = self.root / "brand/music.wav"
        subprocess.run([
            self.ffmpeg, "-hide_banner", "-loglevel", "error", "-y",
            "-f", "lavfi", "-i", "sine=frequency=220:sample_rate=48000:duration=8",
            "-c:a", "pcm_s16le", str(self.music),
        ], check=True, capture_output=True, text=True)
        self.write_json("sources.json", [
            {"id": "source", "file": "media/source.mp4", "transcript_file": "transcripts/source.json"}
        ])
        self.write_json("transcripts/source.json", [
            {"start": 0, "end": 4, "text": "First approved clip", "approved": True},
            {"start": 4, "end": 8, "text": "Second approved clip", "approved": True},
        ])
        config = json.loads((self.root / "config.json").read_text(encoding="utf-8"))
        config.update({"product_id": "integrity", "theme": {"name": "demo", "keywords": ["approved"]},
                       "target_seconds": 8, "count": 1, "cta": "Learn more", "music_file": "brand/music.wav"})
        self.write_json("config.json", config)

    def tearDown(self) -> None:
        self.temporary.cleanup()

    def write_json(self, relative: str, value: object) -> None:
        path = self.root / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(value, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    def write_plan(self, versions: list[object]) -> Path:
        config = json.loads((self.root / "config.json").read_text(encoding="utf-8"))
        path = self.root / "plans/manual/plan.json"
        self.write_json("plans/manual/plan.json", {
            "versions": versions,
            "settings": {"font_file": config["font_file"], "font_family": config["font_family"],
                         "music_file": "brand/music.wav", "music_volume": 0.1, "cta": "Learn more",
                         "target_seconds": 8},
        })
        return path

    def clip(self, start: float, end: float, text: str, duration: float) -> dict[str, object]:
        return {"source_id": "source", "source_file": "media/source.mp4", "transcript_file": "transcripts/source.json",
                "start": start, "end": end, "duration": duration, "text": text}

    def test_render_derives_timing_and_writes_expected_codecs(self) -> None:
        plan = self.write_plan([{
            "video_id": "integrity-001", "hook": "First approved clip", "cta": "Learn more",
            "content_seconds": -999,
            "sequence": [self.clip(0, 4, "First approved clip", 99), self.clip(4, 8, "Second approved clip", 0.01)],
        }])
        manifest_path = factory.render(self.root, plan.relative_to(self.root).as_posix())
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        video = manifest["videos"][0]
        self.assertEqual(video["status"], "rendered")
        self.assertEqual(manifest["output_spec"]["video"], {
            "codec": "h264", "width": 1080, "height": 1920, "pixel_format": "yuv420p", "fps": 30,
        })
        self.assertEqual(manifest["output_spec"]["audio"]["codec"], "aac")
        self.assertIn("platform overlays vary", manifest["output_spec"]["subtitle_layout"]["scope"])
        self.assertEqual(video["actual_seconds"], 8.0)
        self.assertEqual([item["duration"] for item in video["sequence"]], [4.0, 4.0])
        ass = (self.root / video["output_file"]).with_suffix(".ass").read_text(encoding="utf-8")
        self.assertIn("0:00:04.00", ass)
        self.assertIn("0:00:08.00", ass)
        probe = subprocess.run([
            self.ffprobe, "-v", "error", "-show_entries",
            "stream=codec_type,codec_name,pix_fmt,sample_rate,channels:format=format_name,duration",
            "-of", "json", str(self.root / video["output_file"]),
        ], check=True, capture_output=True, text=True)
        metadata = json.loads(probe.stdout)
        video_stream = next(stream for stream in metadata["streams"] if stream["codec_type"] == "video")
        audio_stream = next(stream for stream in metadata["streams"] if stream["codec_type"] == "audio")
        self.assertEqual((video_stream["codec_name"], video_stream["pix_fmt"]), ("h264", "yuv420p"))
        self.assertEqual((audio_stream["codec_name"], audio_stream["sample_rate"], audio_stream["channels"]),
                         ("aac", "48000", 2))
        self.assertIn("mp4", metadata["format"]["format_name"])
        self.assertAlmostEqual(float(metadata["format"]["duration"]), 8.0, delta=.3)

    def test_ass_preserves_manual_line_breaks_and_escapes_override_syntax(self) -> None:
        ass_path = self.root / "manual.ass"
        factory._write_ass(ass_path, [
            {"duration": 2, "text": "Line one\nLine {two}\\tag"},
        ], "Call\nNow", "Arial")
        text = ass_path.read_text(encoding="utf-8")
        self.assertIn(r"Line one\NLine ｛two｝＼tag", text)
        self.assertIn(r"Call\NNow", text)
        self.assertIn("MarginL, MarginR, MarginV", text)

    def test_render_rejects_approved_timestamp_beyond_media_duration(self) -> None:
        self.write_json("transcripts/source.json", [
            {"start": 0, "end": 9, "text": "Past source end", "approved": True}
        ])
        plan = self.write_plan([{
            "video_id": "integrity-002", "hook": "Past source end", "cta": "Learn more",
            "content_seconds": 9, "sequence": [self.clip(0, 9, "Past source end", 9)],
        }])
        with self.assertRaisesRegex(factory.FactoryError, "渲染失敗"):
            factory.render(self.root, plan.relative_to(self.root).as_posix())
        manifest_path = max(self.root.glob("renders/*/manifest.json"), key=lambda path: path.stat().st_mtime)
        record = json.loads(manifest_path.read_text(encoding="utf-8"))["videos"][0]
        self.assertEqual(record["status"], "failed")
        self.assertIn("超過來源影片片長", record["error"])

    def test_invalid_version_shape_is_recorded_in_manifest(self) -> None:
        plan = self.write_plan(["not-an-object"])
        with self.assertRaisesRegex(factory.FactoryError, "渲染失敗"):
            factory.render(self.root, plan.relative_to(self.root).as_posix())
        manifest_path = max(self.root.glob("renders/*/manifest.json"), key=lambda path: path.stat().st_mtime)
        record = json.loads(manifest_path.read_text(encoding="utf-8"))["videos"][0]
        self.assertEqual(record["status"], "failed")
        self.assertEqual(record["error"], "version 格式錯誤")


if __name__ == "__main__":
    unittest.main()
