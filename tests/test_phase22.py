import inspect
import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import ai_workflow
import factory
import gui
import transcript_tools
import workflow_status


class Phase22Tests(unittest.TestCase):
    def test_opening_card_repairs_and_six_second_hook_is_warning_eligible(self):
        card,note=ai_workflow._repair_opening_card("全新治療效果123","別只看菌數，要看菌株能不能活著")
        self.assertEqual(card,"別只看菌數");self.assertIn("自動改寫",note)
        self.assertTrue(ai_workflow._semantic_complete({"duration":5.9,"boundary_reason":"whisper_segment"}))
        self.assertFalse(ai_workflow._semantic_complete({"duration":8.1,"boundary_reason":"whisper_segment"}))

    def test_time_ranges_parse_persist_and_filter_before_ai(self):
        values={"brand":"b","product_name":"p","product_id":"p","ta":"t","theme":"x","direction":"d","cta":"c",
                "target_seconds":"30","count":"5","include_ranges":"422 42:40–49:11","exclude_ranges":"422 45:00–46:00"}
        brief=gui.validate_brief(values)
        self.assertEqual(brief["include_ranges"],[{"source_id":"422","start":2560.0,"end":2951.0}])
        with tempfile.TemporaryDirectory() as value:
            root=Path(value).resolve();(root/"transcripts").mkdir();(root/"media").mkdir();(root/"media/a.mp4").write_bytes(b"x")
            (root/"sources.json").write_text(json.dumps([{"id":"422","file":"media/a.mp4","transcript_file":"transcripts/a.json"}]))
            (root/"transcripts/a.json").write_text(json.dumps([
                {"start":2550,"end":2554,"text":"outside","boundary_reason":"whisper_segment"},
                {"start":2570,"end":2574,"text":"inside","boundary_reason":"whisper_segment"},
                {"start":2701,"end":2705,"text":"excluded","boundary_reason":"whisper_segment"}],ensure_ascii=False))
            scoped={**brief,"approved_claims":[],"forbidden_claims":[],"allowed_source_ids":["422"],"include_images":False,"max_requests":3}
            clips,_,_=ai_workflow._load_clips(root,ai_workflow._validate_brief(scoped))
            self.assertEqual([clip["text"] for clip in clips],["inside"])

    def test_used_plan_ranges_are_available_for_one_click_exclusion(self):
        with tempfile.TemporaryDirectory() as value:
            root=Path(value);path=root/"plans/x/plan.json";path.parent.mkdir(parents=True)
            path.write_text(json.dumps({"versions":[{"sequence":[{"source_id":"422","start":10,"end":14}]}]}))
            self.assertEqual(workflow_status.format_time_ranges(workflow_status.approved_time_ranges(root)),"422 00:10–00:14")

    def test_mlx_lookup_prefers_project_venv(self):
        self.assertEqual(Path(factory._require_program("mlx_whisper")).resolve(),(Path(factory.__file__).parent/".venv/bin/mlx_whisper").resolve())

    def test_hallucination_detection_and_mlx_safety_arguments(self):
        self.assertEqual(factory._hallucination_reason("ご視聴ありがとうございました"),"非中文輸出")
        self.assertEqual(factory._hallucination_reason("嗯嗯嗯嗯嗯"),"單字元重複")
        with tempfile.TemporaryDirectory() as value:
            root=Path(value);factory.init_product(root);(root/"media/a.mp4").write_bytes(b"x")
            (root/"sources.json").write_text(json.dumps([{"id":"a","file":"media/a.mp4","transcript_file":"transcripts/a.json"}]))
            calls=[]
            def run(command,**_kwargs):
                calls.append(command);output=Path(command[command.index("--output-dir")+1])/"a.json"
                output.write_text(json.dumps({"segments":[{"start":0,"end":4,"text":"益生菌是測試","words":[{"word":"益生菌是測試","start":0,"end":4}]}]},ensure_ascii=False));return SimpleNamespace(returncode=0,stdout="",stderr="")
            with mock.patch.object(factory,"_require_program",side_effect=lambda name:f"/fake/{name}"),mock.patch.object(factory,"_mean_volume_db",return_value=-20),mock.patch.object(factory,"_to_traditional_chinese",side_effect=lambda text:text),mock.patch.object(factory.subprocess,"run",side_effect=run):
                report=factory.transcribe(root,model="large-v3-turbo-mlx")
            self.assertEqual(report["completed"],["a"])
            self.assertIn("--condition-on-previous-text",calls[0]);self.assertIn("--hallucination-silence-threshold",calls[0])

    def test_hallucinated_mlx_segment_is_retranscribed_with_small(self):
        with tempfile.TemporaryDirectory() as value:
            root=Path(value);factory.init_product(root);(root/"media/a.mp4").write_bytes(b"x")
            (root/"sources.json").write_text(json.dumps([{"id":"a","file":"media/a.mp4","transcript_file":"transcripts/a.json"}]))
            calls=[]
            def run(command,**_kwargs):
                calls.append(command)
                if "mlx_whisper" in command[0]:
                    output=Path(command[command.index("--output-dir")+1])/"a.json"
                    text="ご視聴ありがとうございました"
                else:
                    output=Path(command[command.index("--output_dir")+1])/"a.json"
                    text="益生菌要看菌株能不能活著"
                output.write_text(json.dumps({"segments":[{"start":0,"end":4,"text":text,"words":[{"word":text,"start":0,"end":4}]}]},ensure_ascii=False))
                return SimpleNamespace(returncode=0,stdout="",stderr="")
            with mock.patch.object(factory,"_require_program",side_effect=lambda name:f"/fake/{name}"),mock.patch.object(factory,"_mean_volume_db",return_value=-20),mock.patch.object(factory,"_to_traditional_chinese",side_effect=lambda text:text),mock.patch.object(factory.subprocess,"run",side_effect=run):
                report=factory.transcribe(root,model="large-v3-turbo-mlx")
            self.assertEqual(len(report["retranscribed_segments"]),1)
            self.assertIn("small",calls[1]);self.assertIn("--clip_timestamps",calls[1])
            transcript=json.loads((root/"transcripts/a.json").read_text())
            self.assertIn("益生菌",transcript[0]["text"])

    def test_quiet_audio_uses_loudness_normalization(self):
        with mock.patch.object(factory.subprocess,"run",return_value=SimpleNamespace(returncode=0,stdout="",stderr="")) as run:
            factory._normalize_quiet_audio("ffmpeg",Path("in.mp4"),Path("out.wav"))
        self.assertTrue(any("loudnorm=" in value for value in run.call_args.args[0]))

    def test_transcribe_done_refreshes_sources(self):
        fake=SimpleNamespace(_refresh_sources=mock.Mock(),status=SimpleNamespace(set=mock.Mock()),_notify=mock.Mock(),_result_dialog=mock.Mock())
        gui.VideoFactoryApp._transcribe_done(fake,{"completed":[],"skipped":[],"failed":[],"needs_review":[],"retranscribed_segments":[]})
        fake._refresh_sources.assert_called_once()

    def test_brief_save_button_is_created_before_long_form(self):
        source=inspect.getsource(gui.VideoFactoryApp._brief_ui)
        self.assertLess(source.index('text="儲存需求"'),source.index("fields ="))

    def test_result_windows_bind_button_escape_and_command_w(self):
        window=mock.Mock();gui.bind_close_shortcuts(window)
        window.protocol.assert_called_once_with("WM_DELETE_WINDOW",window.destroy)
        events=[call.args[0] for call in window.bind.call_args_list]
        self.assertEqual(events,["<Escape>","<Command-w>"])

    def test_glossary_blocks_unsafe_entries_and_reports_each_count(self):
        for wrong,correct in (("陽明生","陽明生醫"),("菌","益生菌")):
            with self.assertRaises(ValueError):transcript_tools.validate_entry(wrong,correct,{})
        with self.assertRaises(ValueError):transcript_tools.validate_entry("益生","好菌",{"舊錯字":"益生菌"})
        with self.assertRaises(ValueError):transcript_tools.validate_entry("新錯字","陽明生醫",{"陽明生":"正確舊詞"})
        with tempfile.TemporaryDirectory() as value:
            root=Path(value);(root/"transcripts").mkdir();(root/"sources.json").write_text(json.dumps([{"transcript_file":"transcripts/a.json"}]))
            (root/"transcripts/a.json").write_text(json.dumps([{"text":"一生菌和運期，一生菌"}],ensure_ascii=False))
            transcript_tools.save_glossary(root,{"一生菌":"益生菌","運期":"孕期"})
            result=transcript_tools.apply_to_project(root)
            self.assertEqual(result["by_term"],{"一生菌":2,"運期":1})


if __name__ == "__main__":unittest.main()
