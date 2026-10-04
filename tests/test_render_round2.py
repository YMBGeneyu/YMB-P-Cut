from __future__ import annotations

import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import factory  # noqa: E402


class RenderRound2Tests(unittest.TestCase):
    def setUp(self) -> None:
        self.temporary = tempfile.TemporaryDirectory(prefix="render-round2-")
        self.root = (Path(self.temporary.name) / "product").resolve()
        factory.init_product(self.root)
        self.ffmpeg = factory._require_program("ffmpeg")
        self.ffprobe = factory._require_program("ffprobe")
        self.media = self.root / "media/source.mp4"
        subprocess.run([
            self.ffmpeg, "-hide_banner", "-loglevel", "error", "-y",
            "-f", "lavfi", "-i", "testsrc2=s=640x360:r=24:d=5",
            "-f", "lavfi", "-i", "sine=frequency=440:sample_rate=44100:duration=5",
            "-c:v", "libx264", "-bf", "3", "-pix_fmt", "yuv420p", "-c:a", "aac", "-shortest", str(self.media),
        ], check=True, capture_output=True, text=True)

    def tearDown(self) -> None:
        self.temporary.cleanup()

    def write(self, relative: str, value: object) -> None:
        path = self.root / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(value, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    def configure(self, transcript: list[dict[str, object]]) -> None:
        self.write("sources.json", [{"id": "s", "file": "media/source.mp4", "transcript_file": "transcripts/s.json"}])
        self.write("transcripts/s.json", transcript)
        config = json.loads((self.root / "config.json").read_text(encoding="utf-8"))
        config.update({"product_id": "round2", "theme": {"name": "x", "keywords": ["clip"]},
                       "target_seconds": 8, "count": 1, "cta": "CTA"})
        self.write("config.json", config)

    def test_thirty_cuts_share_frame_sample_and_ass_timeline(self) -> None:
        transcript = []
        sequence = []
        for index in range(30):
            start = index * .117
            end = start + .117
            text = f"clip {index}"
            transcript.append({"start": start, "end": end, "text": text, "approved": True})
            sequence.append({"source_id": "s", "source_file": "media/source.mp4", "transcript_file": "transcripts/s.json",
                             "start": start, "end": end, "duration": .117, "text": text})
        self.configure(transcript)
        self.write("plans/round2/plan.json", {
            "versions": [{"video_id": "round2-source-id", "hook": "clip 0", "cta": "CTA", "ai": {"hypothesis": "trace"},
                          "sequence": sequence}],
            "settings": {"font_file": None, "font_family": None, "music_file": None, "music_volume": .1,
                         "layout": "blur_fit"},
        })
        manifest_path = factory.render(self.root, "plans/round2/plan.json")
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        record = manifest["videos"][0]
        self.assertEqual(record["status"], "rendered")
        self.assertEqual(record["video_id"], "round2-source-id")
        self.assertEqual(record["ai"], {"hypothesis": "trace"})
        self.assertTrue(record["export_id"].endswith("-001"))
        self.assertEqual(sum(item["frame_count"] for item in record["timeline"]), 105)
        self.assertEqual(sum(item["sample_count"] for item in record["timeline"]), 168000)
        self.assertAlmostEqual(record["timeline"][-1]["timeline_end"], 3.5, places=6)
        self.assertAlmostEqual(sum(item["source_duration"] for item in record["timeline"]), 3.51, places=5)
        output = self.root / record["output_file"]
        probe = subprocess.run([
            self.ffprobe, "-v", "error", "-count_frames", "-show_entries",
            "stream=codec_type,nb_read_frames,duration,sample_rate", "-of", "json", str(output),
        ], check=True, capture_output=True, text=True)
        streams = json.loads(probe.stdout)["streams"]
        video = next(item for item in streams if item["codec_type"] == "video")
        audio = next(item for item in streams if item["codec_type"] == "audio")
        self.assertEqual(int(video["nb_read_frames"]), 105)
        self.assertAlmostEqual(float(video["duration"]), 3.5, delta=1 / 30)
        self.assertAlmostEqual(float(audio["duration"]), 3.5, delta=1 / 30)
        self.assertEqual(audio["sample_rate"], "48000")
        ass = output.with_suffix(".ass").read_text(encoding="utf-8")
        self.assertIn("0:00:03.50", ass)
        self.assertEqual(manifest["output_spec"]["layout"], "blur_fit")
        self.assertIn("I=-16", manifest["output_spec"]["audio_processing"]["per_clip_loudness"])
        volume = subprocess.run([
            self.ffmpeg, "-hide_banner", "-ss", "0.7", "-t", "2.4", "-i", str(output),
            "-af", "volumedetect", "-f", "null", "-",
        ], check=True, capture_output=True, text=True)
        marker = "mean_volume:"
        line = next(line for line in volume.stderr.splitlines() if marker in line)
        self.assertGreater(float(line.split(marker, 1)[1].split(" dB", 1)[0].strip()), -50.0)

    def test_layout_preview_variants_and_retention(self) -> None:
        previews = self.root / "previews"
        previews.mkdir()
        for index in range(factory.PREVIEW_KEEP_COUNT + 3):
            path = previews / f"preview-old-{index:02d}.jpg"
            path.write_bytes(b"old")
        blur = factory.preview_frame(self.root, "media/source.mp4", 1.0, layout="blur_fit")
        crop = factory.preview_frame(self.root, "media/source.mp4", 1.0, layout="center_crop")
        self.assertTrue(blur.is_file() and crop.is_file())
        self.assertLessEqual(len(list(previews.glob("preview-*.jpg"))), factory.PREVIEW_KEEP_COUNT)
        with self.assertRaisesRegex(factory.FactoryError, "layout"):
            factory.preview_frame(self.root, "media/source.mp4", 1.0, layout="unknown")

    def test_needs_review_cannot_be_planned_or_render_approved(self) -> None:
        segment = {"start": 0, "end": 4, "text": "clip unsafe", "approved": True, "needs_review": True,
                   "review_reason": "missing word timestamps"}
        self.configure([segment])
        plan = json.loads(factory.plan(self.root).read_text(encoding="utf-8"))
        self.assertEqual(plan["versions"], [])
        self.write("plans/manual/plan.json", {
            "versions": [{"video_id": "bad", "hook": "bad", "cta": "CTA", "sequence": [
                {"source_id": "s", "source_file": "media/source.mp4", "transcript_file": "transcripts/s.json",
                 "start": 0, "end": 4, "duration": 4, "text": "clip unsafe"}]}],
            "settings": {"font_file": None, "font_family": None, "music_file": None, "layout": "blur_fit"},
        })
        with self.assertRaisesRegex(factory.FactoryError, "渲染失敗"):
            factory.render(self.root, "plans/manual/plan.json")
        manifest = json.loads(max(self.root.glob("renders/*/manifest.json"), key=lambda p: p.stat().st_mtime).read_text(encoding="utf-8"))
        self.assertIn("approved", manifest["videos"][0]["error"])

    def test_transcribe_isolates_source_failure_and_reports_review_count(self) -> None:
        second = self.root / "media/second.mp4"
        second.write_bytes(self.media.read_bytes())
        self.write("sources.json", [
            {"id": "bad", "file": "media/source.mp4", "transcript_file": "transcripts/bad.json"},
            {"id": "good", "file": "media/second.mp4", "transcript_file": "transcripts/good.json"},
        ])
        calls = 0

        def fake_run(command, **_kwargs):
            nonlocal calls
            calls += 1
            if calls == 1:
                return subprocess.CompletedProcess(command, 1, "", "bad source")
            output = Path(command[command.index("--output_dir") + 1]) / "second.json"
            output.write_text(json.dumps({"segments": [{"start": 0, "end": 9, "text": "needs review"}]}), encoding="utf-8")
            return subprocess.CompletedProcess(command, 0, "", "")

        with mock.patch.object(factory, "_require_program", side_effect=lambda name: f"/fake/{name}"), \
             mock.patch.object(factory.subprocess, "run", side_effect=fake_run):
            report = factory.transcribe(self.root)
        self.assertEqual(report["completed"], ["good"])
        self.assertEqual(report["failed"][0]["source_id"], "bad")
        self.assertEqual(report["needs_review"], [{"source_id": "good", "count": 1}])

    def test_per_clip_loudness_reduces_large_level_difference_without_silencing_tail(self) -> None:
        quiet = self.root / "media/quiet.mp4"
        subprocess.run([
            self.ffmpeg, "-hide_banner", "-loglevel", "error", "-y",
            "-f", "lavfi", "-i", "color=c=blue:s=640x360:r=24:d=2",
            "-f", "lavfi", "-i", "sine=frequency=440:sample_rate=48000:duration=2",
            "-filter:a", "volume=0.1", "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac", "-shortest", str(quiet),
        ], check=True, capture_output=True, text=True)
        self.write("sources.json", [
            {"id": "normal", "file": "media/source.mp4", "transcript_file": "transcripts/normal.json"},
            {"id": "quiet", "file": "media/quiet.mp4", "transcript_file": "transcripts/quiet.json"},
        ])
        self.write("transcripts/normal.json", [{"start": 0, "end": 1, "text": "normal", "approved": True}])
        self.write("transcripts/quiet.json", [{"start": 0, "end": 1, "text": "quiet", "approved": True}])
        sequence = [
            {"source_id": "normal", "source_file": "media/source.mp4", "transcript_file": "transcripts/normal.json",
             "start": 0, "end": 1, "duration": 1, "text": "normal"},
            {"source_id": "quiet", "source_file": "media/quiet.mp4", "transcript_file": "transcripts/quiet.json",
             "start": 0, "end": 1, "duration": 1, "text": "quiet"},
        ]
        self.write("plans/loudness/plan.json", {
            "versions": [{"video_id": "loudness", "hook": "normal", "cta": "CTA", "sequence": sequence}],
            "settings": {"font_file": None, "font_family": None, "music_file": None, "layout": "center_crop"},
        })
        manifest = json.loads(factory.render(self.root, "plans/loudness/plan.json").read_text(encoding="utf-8"))
        output = self.root / manifest["videos"][0]["output_file"]

        def mean_volume(start: float) -> float:
            measured = subprocess.run([
                self.ffmpeg, "-hide_banner", "-ss", str(start), "-t", "0.6", "-i", str(output),
                "-map", "0:a:0", "-vn", "-af", "volumedetect", "-f", "null", "-",
            ], capture_output=True, text=True)
            self.assertEqual(measured.returncode, 0, measured.stderr)
            line = next(line for line in measured.stderr.splitlines() if "mean_volume:" in line)
            return float(line.split("mean_volume:", 1)[1].split(" dB", 1)[0].strip())

        first = mean_volume(.2)
        second = mean_volume(1.2)
        self.assertLess(abs(first - second), 4.0)
        self.assertGreater(second, -50.0)


if __name__ == "__main__":
    unittest.main()
