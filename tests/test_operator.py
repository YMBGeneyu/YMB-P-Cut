from __future__ import annotations

import json
import importlib.util
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock


FACTORY_DIR = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("video_factory_workflow_operator", FACTORY_DIR / "workflow_operator.py")
assert spec is not None and spec.loader is not None
operator_module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(operator_module)


class OperatorTests(unittest.TestCase):
    def test_import_requires_initialized_product_without_creating_media(self):
        with tempfile.TemporaryDirectory() as directory:
            product=Path(directory)/"unfinished"
            source=Path(directory)/"input.mp4"
            source.write_bytes(b"test")
            with self.assertRaisesRegex(operator_module.OperatorError,"初始化"):
                operator_module.import_media(product,source)
            self.assertFalse(product.exists())
            self.assertEqual(source.read_bytes(),b"test")

    def setUp(self) -> None:
        self.temporary = tempfile.TemporaryDirectory(prefix="operator 測試 ' ")
        self.base = Path(self.temporary.name)
        self.product = self.base / "產品 有空白 ' apostrophe"
        self.product.mkdir()
        (self.product / "media").mkdir()
        (self.product / "transcripts").mkdir()
        self.write_json(
            "config.json",
            {
                "product_id": "test-product",
                "theme": {"name": "保存", "keywords": ["保存"]},
                "target_seconds": 8,
                "count": 1,
                "cta": "查看資訊",
            },
        )
        self.write_json("sources.json", [])

    def tearDown(self) -> None:
        self.temporary.cleanup()

    def write_json(self, relative: str, value: object) -> None:
        target = self.product / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(json.dumps(value, ensure_ascii=False) + "\n", encoding="utf-8")

    def read_sources(self) -> list[dict[str, object]]:
        return json.loads((self.product / "sources.json").read_text(encoding="utf-8"))

    def make_media(self, path: Path, payload: bytes = b"local-video") -> Path:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(payload)
        return path

    def test_plain_and_shell_escaped_paths_support_spaces_chinese_and_apostrophe(self) -> None:
        media = self.make_media(self.base / "來源 中文 O'Brien clip.mp4")
        self.assertEqual(operator_module.parse_dragged_path(str(media)), media.resolve())
        escaped = str(media).replace(" ", "\\ ").replace("'", "\\'")
        self.assertEqual(operator_module.parse_dragged_path(escaped), media.resolve())

    def test_malformed_dragged_path_has_operator_error(self) -> None:
        with self.assertRaises(operator_module.OperatorError):
            operator_module.parse_dragged_path("   ")
        with self.assertRaises(operator_module.OperatorError):
            operator_module.parse_dragged_path("'unterminated")
        with self.assertRaises(operator_module.OperatorError):
            operator_module.parse_dragged_path("one two")

    def test_import_is_idempotent_and_preserves_existing_approval(self) -> None:
        incoming = self.make_media(self.base / "匯入資料" / "同一支影片.mp4")
        copied, added = operator_module.import_media(self.product, incoming)
        self.assertEqual((copied, added), (1, 1))
        sources = self.read_sources()
        transcript = self.product / str(sources[0]["transcript_file"])
        transcript.write_text('[{"text":"已核准","approved":true}]\n', encoding="utf-8")

        copied, added = operator_module.import_media(self.product, incoming)
        self.assertEqual((copied, added), (0, 0))
        self.assertEqual(len(self.read_sources()), 1)
        self.assertTrue(json.loads(transcript.read_text(encoding="utf-8"))[0]["approved"])

    def test_importing_own_media_directory_registers_without_copying(self) -> None:
        original = self.make_media(self.product / "media" / "公司 素材.mp4")
        copied, added = operator_module.import_media(self.product, self.product / "media")
        self.assertEqual((copied, added), (0, 1))
        self.assertEqual(len(list((self.product / "media").glob("*.mp4"))), 1)
        self.assertEqual(self.read_sources()[0]["file"], f"media/{original.name}")

    def test_same_content_under_two_names_is_registered_once(self) -> None:
        self.make_media(self.product / "media" / "a.mp4", b"same")
        self.make_media(self.product / "media" / "b.MP4", b"same")
        self.assertEqual(operator_module.register_media(self.product), 1)
        self.assertEqual(operator_module.register_media(self.product), 0)
        self.assertEqual(len(self.read_sources()), 1)

    def test_register_ignores_source_file_that_escapes_product(self) -> None:
        outside = self.make_media(self.base / "outside.mp4")
        self.write_json(
            "sources.json",
            [{"id": "outside", "file": str(outside), "transcript_file": "transcripts/outside.json"}],
        )
        self.assertEqual(operator_module.register_media(self.product), 0)
        self.assertNotIn("sha256", self.read_sources()[0])

    def test_review_rejects_transcript_path_escape(self) -> None:
        outside = self.base / "outside.json"
        outside.write_text("[]\n", encoding="utf-8")
        self.write_json(
            "sources.json",
            [{"id": "outside", "file": "media/x.mp4", "transcript_file": str(outside)}],
        )
        with self.assertRaisesRegex(operator_module.OperatorError, "離開產品資料夾"):
            operator_module.review_segments(self.product)

    def test_bad_sources_json_reports_operator_error(self) -> None:
        (self.product / "sources.json").write_text("{broken\n", encoding="utf-8")
        with self.assertRaisesRegex(operator_module.OperatorError, "JSON 格式錯誤"):
            operator_module.load_sources(self.product)

    def _transcribe_side_effect(self, product: Path, command: str) -> bool:
        if command == "transcribe":
            source = operator_module.load_sources(product)[0]
            self.write_json(
                str(source["transcript_file"]),
                [{"start": 0.0, "end": 2.0, "text": "保存方式", "approved": False}],
            )
        return True

    def test_complete_flow_option_7_runs_transcribe_review_plan_and_render(self) -> None:
        incoming = self.make_media(self.base / "新素材 ' 中文.mp4")
        answers = iter(["7", str(incoming), "a", "all", "q"])
        with mock.patch("builtins.input", side_effect=lambda _="": next(answers)), mock.patch.object(
            operator_module, "run_factory", side_effect=self._transcribe_side_effect
        ) as run:
            self.assertEqual(operator_module.interactive(self.product), 0)
        self.assertEqual([call.args[1] for call in run.call_args_list], ["transcribe", "plan", "render"])
        source = self.read_sources()[0]
        transcript = json.loads((self.product / str(source["transcript_file"])).read_text(encoding="utf-8"))
        self.assertTrue(transcript[0]["approved"])

    def test_cancelled_review_stops_before_plan_and_render(self) -> None:
        incoming = self.make_media(self.base / "cancel.mp4")
        answers = iter([str(incoming), "q"])
        with mock.patch("builtins.input", side_effect=lambda _="": next(answers)), mock.patch.object(
            operator_module, "run_factory", side_effect=self._transcribe_side_effect
        ) as run:
            operator_module.guided_full_flow(self.product)
        self.assertEqual([call.args[1] for call in run.call_args_list], ["transcribe"])


if __name__ == "__main__":
    unittest.main()
