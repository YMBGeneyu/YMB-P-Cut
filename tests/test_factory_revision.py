from __future__ import annotations

import json
import re
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock


FACTORY_DIR = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(FACTORY_DIR))
import factory  # noqa: E402


class TranscriptRevisionTests(unittest.TestCase):
    def test_unpunctuated_words_split_on_pause_and_eight_second_limit(self) -> None:
        words = []
        for index in range(24):
            start = index * .55 + (1.0 if index >= 6 else 0)
            words.append({"word": f"w{index}", "start": start, "end": start + .45})
        result = factory._whisper_transcript_segments([{"words": words}])
        self.assertGreaterEqual(len(result), 3)
        self.assertTrue(all(item["end"] - item["start"] <= 8.0 for item in result))
        self.assertEqual("".join(item["text"] for item in result), "".join(item["word"] for item in words))
        self.assertEqual(result[0]["end"], words[5]["end"])

    def test_missing_word_timestamps_preserve_each_traceable_source_segment(self) -> None:
        raw = [
            {"start": index * 6.0, "end": (index + 1) * 6.0, "text": f"segment-{index}"}
            for index in range(100)
        ]
        result = factory._whisper_transcript_segments(raw)
        self.assertEqual(len(result), 100)
        self.assertEqual((result[0]["start"], result[-1]["end"]), (0.0, 600.0))
        self.assertTrue(all(item["end"] - item["start"] == 6.0 for item in result))

    def test_long_segment_without_word_timestamps_is_rejected_without_guessing(self) -> None:
        result = factory._whisper_transcript_segments([
            {"start": 0, "end": 600, "text": "no trustworthy internal alignment"},
        ])
        self.assertEqual(len(result), 1)
        self.assertTrue(result[0]["needs_review"])
        self.assertFalse(result[0]["approved"])
        self.assertIn("未推測", result[0]["review_reason"])

    def test_six_hundred_seconds_of_unpunctuated_word_timestamps_stays_usable(self) -> None:
        words = [
            {"word": f"token{index}", "start": index * .6, "end": index * .6 + .5}
            for index in range(1000)
        ]
        result = factory._whisper_transcript_segments([{"words": words}])
        self.assertGreater(len(result), 70)
        self.assertTrue(all(item["end"] - item["start"] <= 8.0 for item in result))
        self.assertEqual("".join(item["text"] for item in result), "".join(item["word"] for item in words))


class FactoryRevisionFFmpegTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temporary = tempfile.TemporaryDirectory(prefix="factory-revision-")
        self.root = (Path(self.temporary.name) / "product").resolve()
        factory.init_product(self.root)
        self.ffmpeg = factory._require_program("ffmpeg")
        self.ffprobe = factory._require_program("ffprobe")
        self.media = self.root / "media/source.mp4"
        subprocess.run([
            self.ffmpeg, "-hide_banner", "-loglevel", "error", "-y",
            "-f", "lavfi", "-i", "testsrc2=s=640x360:r=24:d=10",
            "-f", "lavfi", "-i", "sine=frequency=440:sample_rate=48000:duration=10",
            "-c:v", "libx264", "-bf", "3", "-pix_fmt", "yuv420p", "-c:a", "aac", "-shortest", str(self.media),
        ], check=True, capture_output=True, text=True)
        self.write_json("sources.json", [
            {"id": "source", "file": "media/source.mp4", "transcript_file": "transcripts/source.json"}
        ])
        self.write_json("transcripts/source.json", [
            {"start": 2.0, "end": 6.0, "text": "approved demo", "approved": True},
            {"start": 6.0, "end": 10.0, "text": "approved second", "approved": True},
        ])
        config = json.loads((self.root / "config.json").read_text(encoding="utf-8"))
        config.update({"product_id": "revision", "theme": {"name": "demo", "keywords": ["approved"]},
                       "target_seconds": 8, "count": 1, "cta": "Learn more"})
        self.write_json("config.json", config)

    def tearDown(self) -> None:
        self.temporary.cleanup()

    def write_json(self, relative: str, value: object) -> None:
        path = self.root / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(value, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    def test_preview_frame_is_portrait_and_has_no_black_corner_bars(self) -> None:
        preview = factory.preview_frame(self.root, "media/source.mp4", 3.0)
        self.assertEqual(preview.parent, self.root / "previews")
        probe = subprocess.run([
            self.ffprobe, "-v", "error", "-show_entries", "stream=width,height", "-of", "json", str(preview),
        ], check=True, capture_output=True, text=True)
        stream = json.loads(probe.stdout)["streams"][0]
        self.assertEqual((stream["width"], stream["height"]), (1080, 1920))
        corner = subprocess.run([
            self.ffmpeg, "-hide_banner", "-loglevel", "error", "-i", str(preview),
            "-vf", "crop=20:20:0:0,signalstats,metadata=print:file=-", "-frames:v", "1", "-f", "null", "-",
        ], check=True, capture_output=True, text=True)
        match = re.search(r"lavfi\.signalstats\.YAVG=([0-9.]+)", corner.stdout)
        self.assertIsNotNone(match)
        self.assertGreater(float(match.group(1)), 18.0)
        reference = self.root / "reference.jpg"
        subprocess.run([
            self.ffmpeg, "-hide_banner", "-loglevel", "error", "-y", "-ss", "3.000", "-i", str(self.media),
            "-vf", "scale=1080:608", "-frames:v", "1", "-q:v", "2", str(reference),
        ], check=True, capture_output=True, text=True)
        comparison = subprocess.run([
            self.ffmpeg, "-hide_banner", "-i", str(preview), "-i", str(reference),
            "-filter_complex", "[0:v]crop=1080:608:0:656[main];[main][1:v]ssim", "-f", "null", "-",
        ], check=True, capture_output=True, text=True)
        ssim = re.search(r"All:([0-9.]+)", comparison.stderr)
        self.assertIsNotNone(ssim)
        self.assertGreater(float(ssim.group(1)), .94)

    def test_render_uses_unique_named_output_seeked_clip_and_preview(self) -> None:
        plan_path = self.root / "plans/manual/plan.json"
        self.write_json("plans/manual/plan.json", {
            "versions": [{
                "video_id": "unique/video id", "hook": "approved demo", "cta": "Learn more",
                "content_seconds": 4,
                "sequence": [{"source_id": "source", "source_file": "media/source.mp4",
                              "transcript_file": "transcripts/source.json", "start": 2, "end": 6,
                              "duration": 4, "text": "approved demo"}],
            }],
            "settings": {"font_file": None, "font_family": None, "music_file": None,
                         "music_volume": .1, "target_seconds": 8, "cta": "Learn more"},
        })
        manifest_path = factory.render(self.root, plan_path.relative_to(self.root).as_posix())
        record = json.loads(manifest_path.read_text(encoding="utf-8"))["videos"][0]
        self.assertEqual(record["status"], "rendered")
        self.assertRegex(Path(record["output_file"]).name, r"^unique-video-id-[0-9a-f]{12}-render-.*-001\.mp4$")
        self.assertTrue((self.root / record["preview_file"]).is_file())
        probe = subprocess.run([
            self.ffprobe, "-v", "error", "-show_entries", "format=duration", "-of", "json",
            str(self.root / record["output_file"]),
        ], check=True, capture_output=True, text=True)
        self.assertAlmostEqual(float(json.loads(probe.stdout)["format"]["duration"]), 4.0, delta=.25)
        frame_probe = subprocess.run([
            self.ffprobe, "-v", "error", "-select_streams", "v:0", "-read_intervals", "%+0.2",
            "-show_entries", "frame=best_effort_timestamp_time", "-of", "json",
            str(self.root / record["output_file"]),
        ], check=True, capture_output=True, text=True)
        first_video_pts = float(json.loads(frame_probe.stdout)["frames"][0]["best_effort_timestamp_time"])
        self.assertAlmostEqual(first_video_pts, 0.0, delta=.04)

    def test_legacy_plan_ids_are_unique_between_runs(self) -> None:
        first = json.loads(factory.plan(self.root).read_text(encoding="utf-8"))
        second = json.loads(factory.plan(self.root).read_text(encoding="utf-8"))
        self.assertTrue(first["versions"] and second["versions"])
        self.assertNotEqual(first["versions"][0]["video_id"], second["versions"][0]["video_id"])

    def test_force_transcribe_backs_up_only_after_success_and_resets_approval(self) -> None:
        original = (self.root / "transcripts/source.json").read_text(encoding="utf-8")

        def completed(command, **_kwargs):
            output_dir = Path(command[command.index("--output_dir") + 1])
            (output_dir / "source.json").write_text(json.dumps({"segments": [{"words": [
                {"word": "new", "start": 0, "end": 1}, {"word": " transcript。", "start": 1, "end": 2.5},
            ]}]}), encoding="utf-8")
            return subprocess.CompletedProcess(command, 0, "", "")

        with mock.patch.object(factory, "_require_program", side_effect=lambda name: f"/fake/{name}"), \
             mock.patch.object(factory.subprocess, "run", side_effect=completed):
            factory.transcribe(self.root, source_ids=["source"], force=True)
        backups = list((self.root / "transcripts/backups").glob("source-*.json"))
        self.assertEqual(len(backups), 1)
        self.assertEqual(backups[0].read_text(encoding="utf-8"), original)
        current = json.loads((self.root / "transcripts/source.json").read_text(encoding="utf-8"))
        self.assertTrue(current)
        self.assertTrue(all(item["approved"] is False for item in current))

    def test_force_transcribe_failure_preserves_existing_transcript_without_backup(self) -> None:
        original = (self.root / "transcripts/source.json").read_text(encoding="utf-8")
        failure = subprocess.CompletedProcess([], 1, "", "simulated whisper failure")
        with mock.patch.object(factory, "_require_program", side_effect=lambda name: f"/fake/{name}"), \
             mock.patch.object(factory.subprocess, "run", return_value=failure):
            report = factory.transcribe(self.root, source_ids=["source"], force=True)
        self.assertEqual(report["failed"][0]["source_id"], "source")
        self.assertEqual((self.root / "transcripts/source.json").read_text(encoding="utf-8"), original)
        self.assertFalse((self.root / "transcripts/backups").exists())

    def test_long_similar_video_ids_get_distinct_output_files(self) -> None:
        prefix = "p" * 64
        sequence = [{"source_id": "source", "source_file": "media/source.mp4",
                     "transcript_file": "transcripts/source.json", "start": 2, "end": 6,
                     "duration": 4, "text": "approved demo"}]
        plan_path = self.root / "plans/long/plan.json"
        self.write_json("plans/long/plan.json", {
            "versions": [
                {"video_id": prefix + "-A", "hook": "approved demo", "cta": "Learn", "sequence": sequence},
                {"video_id": prefix + "-B", "hook": "approved demo", "cta": "Learn", "sequence": sequence},
            ],
            "settings": {"font_file": None, "font_family": None, "music_file": None, "music_volume": .1},
        })
        manifest = json.loads(factory.render(self.root, plan_path.relative_to(self.root).as_posix()).read_text(encoding="utf-8"))
        names = [Path(item["output_file"]).name for item in manifest["videos"]]
        self.assertEqual(len(names), len(set(names)))
        self.assertTrue(all((self.root / item["output_file"]).is_file() for item in manifest["videos"]))


if __name__ == "__main__":
    unittest.main()
