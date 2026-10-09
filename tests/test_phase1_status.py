import json
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import workflow_status
import ai_workflow
import factory


class Phase1StatusTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.project = Path(self.temporary.name) / "demo"
        for name in ("transcripts", "plans", "renders"):
            (self.project / name).mkdir(parents=True, exist_ok=True)
        workflow_status.write_json(self.project / "config.json", {
            "product_id": "demo", "theme": {"name": "測試", "keywords": ["測試"]},
            "target_seconds": 10, "count": 1, "cta": "了解更多",
        })
        workflow_status.write_json(self.project / "sources.json", [])

    def tearDown(self):
        self.temporary.cleanup()

    def test_product_terms_split_legacy_string_list_and_deduplicate(self):
        self.assertEqual(
            workflow_status.split_product_terms("益生菌、孕期，私密處\n益生菌"),
            ["益生菌", "孕期", "私密處"],
        )
        self.assertEqual(workflow_status.split_product_terms(["產品A,產品B"]), ["產品A", "產品B"])

    def test_repeated_260826_style_transcript_is_suspicious(self):
        rows = [{"start": index, "end": index + 1, "text": "法定人數不足"} for index in range(10)]
        result = workflow_status.transcript_quality(rows)
        self.assertTrue(result["suspicious"])
        self.assertEqual(result["repeated_ratio"], 1.0)
        self.assertIn("重複", result["reasons"][0])

    def test_short_transcript_is_suspicious(self):
        result = workflow_status.transcript_quality([{"text": "太短"}])
        self.assertTrue(result["suspicious"])
        self.assertIn("有效字數", result["reasons"][0])

    def test_project_summary_and_workflow_step_change_without_moving_data(self):
        workflow_status.write_json(self.project / "project.json", {
            "name": "demo", "product": "測試產品", "created_at": "2026-10-08T12:00:00+08:00",
        })
        first = workflow_status.project_summary(self.project)
        self.assertEqual(first["step"], "匯入")
        self.assertEqual(first["product"], "測試產品")
        workflow_status.write_json(self.project / "sources.json", [{
            "id": "s", "file": "media/a.mp4", "transcript_file": "transcripts/s.json",
        }])
        workflow_status.write_json(self.project / "transcripts/s.json", [{"text": "這是足夠長的正常逐字稿測試文字", "start": 0, "end": 3}])
        self.assertEqual(workflow_status.workflow_state(self.project)["step"], "填需求")

    def test_manifest_review_status_adds_fields_and_preserves_existing_fields(self):
        manifest = self.project / "renders/run/manifest.json"
        workflow_status.write_json(manifest, {"created_at": "now", "videos": [{
            "video_id": "v1", "status": "rendered", "output_file": "renders/run/v1.mp4", "hook": "keep",
        }]})
        updated = workflow_status.set_review_status(manifest, 0, "disabled")
        self.assertEqual(updated["review_status"], "disabled")
        self.assertEqual(updated["hook"], "keep")
        self.assertIn("reviewed_at", updated)

    def test_estimate_and_history_contain_required_counts(self):
        workflow_status.write_json(self.project / "sources.json", [{
            "id": "s", "file": "media/a.mp4", "transcript_file": "transcripts/s.json",
        }])
        workflow_status.write_json(self.project / "transcripts/s.json", [
            {"text": f"可用片段 {index}", "start": index, "end": index + 1} for index in range(5)
        ])
        estimate = workflow_status.estimate_ai(self.project, {"count": 10}, ["s"])
        self.assertEqual(estimate["segment_count"], 5)
        self.assertGreater(estimate["request_count"], 0)
        self.assertGreater(estimate["token_count"], 0)
        path = workflow_status.append_history(self.project, {
            "operation": "ai_plan", "condition_summary": {"theme": "測試"},
            "requested_count": 10, "output_count": 0, "request_count": 3, "token_count": 123,
        })
        record = json.loads(path.read_text(encoding="utf-8").splitlines()[0])
        self.assertEqual(record["requested_count"], 10)
        self.assertEqual(record["token_count"], 123)
        self.assertIn("time", record)

    def test_rejection_lines_explain_zero_output_in_plain_language(self):
        lines = workflow_status.rejection_lines({"rejected_versions": [{
            "hypothesis": "孕期訴求", "reason": "duration_too_short",
            "reason_text": "片段共 4.0 秒，相對目標 10 秒太短",
        }]})
        self.assertEqual(lines, ["孕期訴求：片段共 4.0 秒，相對目標 10 秒太短"])

    def test_zero_version_draft_stays_at_ai_planning_step(self):
        workflow_status.write_json(self.project / "sources.json", [{
            "id": "s", "file": "media/a.mp4", "transcript_file": "transcripts/s.json",
        }])
        workflow_status.write_json(self.project / "transcripts/s.json", [{"text": "這是足夠長的逐字稿內容", "start": 0, "end": 3}])
        workflow_status.write_json(self.project / "brief.json", {"product_name": "產品"})
        workflow_status.write_json(self.project / "plans/zero/ai_draft.json", {"versions": [], "rejected_versions": [{"reason": "duration_too_short"}]})
        state = workflow_status.workflow_state(self.project)
        self.assertEqual(state["step"], "AI 規劃")
        self.assertIn("沒有版本通過", state["instruction"])

    def test_mock_ai_zero_output_records_each_rejection_and_history(self):
        (self.project / "media").mkdir()
        (self.project / "media/a.mp4").write_bytes(b"local-only")
        workflow_status.write_json(self.project / "sources.json", [{
            "id": "s", "file": "media/a.mp4", "transcript_file": "transcripts/s.json",
        }])
        workflow_status.write_json(self.project / "transcripts/s.json", [
            {"start": 0, "end": 4, "text": "這裡包含禁用說法", "approved": False, "boundary_reason": "whisper_segment"},
            {"start": 4, "end": 8, "text": "這是第二段正常說明", "approved": False, "boundary_reason": "whisper_segment"},
        ])

        class ZeroClient:
            def __init__(self, _key): pass
            def complete(self, *, schema, name, **_kwargs):
                if name == "clip_index":
                    ids = schema["properties"]["clips"]["items"]["properties"]["clip_id"]["enum"]
                    return {"source_summary": "摘要", "clips": [{"clip_id": value, "summary": "摘要", "roles": ["說明"], "tags": ["產品"]} for value in ids], "_usage": {"input_tokens": 10}}
                if name == "clip_selection":
                    ids = schema["properties"]["candidates"]["items"]["properties"]["clip_id"]["enum"]
                    return {"summary": "摘要", "categories": [{"name": "使用", "reason": "可用"}], "candidates": [{"clip_id": value, "category": "使用", "reason": "可用", "rank": index + 1} for index, value in enumerate(ids)], "_usage": {"input_tokens": 10}}
                ids = schema["properties"]["versions"]["items"]["properties"]["hook_clip_id"]["enum"]
                return {"versions": [{"core_theme_id": "T1", "hypothesis": "禁用版本", "hook_clip_id": ids[0], "body_clip_ids": ids[1:2], "claim_ids": ["C001"], "reason": "測試"}], "shortfall_reason": None, "_usage": {"output_tokens": 20}}

        brief = {"brand": "品牌", "product_id": "demo", "product_name": "產品", "ta": "成人", "theme": "主題",
                 "direction": "方向", "cta": "了解更多", "target_seconds": 10, "count": 1,
                 "approved_claims": ["核准說法"], "forbidden_claims": ["禁用說法"], "allowed_source_ids": ["s"],
                 "include_images": False, "max_requests": 3}
        with mock.patch.object(ai_workflow, "client_factory", ZeroClient):
            draft_path = ai_workflow.plan_with_ai(self.project, brief, "secret", "mock", True)
        draft = workflow_status.read_json(draft_path)
        self.assertEqual(draft["versions"], [])
        self.assertEqual(draft["rejected_versions"][0]["reason"], "forbidden_term")
        self.assertIn("禁用說法", draft["rejected_versions"][0]["reason_text"])
        history = [json.loads(line) for line in (self.project / "history.jsonl").read_text(encoding="utf-8").splitlines()]
        self.assertEqual(history[-1]["output_count"], 0)
        self.assertEqual(history[-1]["rejected_count"], 1)

    def test_macos_notification_uses_osascript_without_shell(self):
        completed = mock.Mock(returncode=0)
        with mock.patch.object(workflow_status.subprocess, "run", return_value=completed) as run:
            self.assertTrue(workflow_status.notify_macos("完成", "已產出 2 支"))
        command = run.call_args.args[0]
        self.assertEqual(command[0], "osascript")
        self.assertEqual(command[-2:], ["完成", "已產出 2 支"])
        self.assertNotIn("shell", run.call_args.kwargs)

    def test_transcription_progress_reports_current_and_total(self):
        (self.project / "media").mkdir()
        (self.project / "media/a.mp4").write_bytes(b"mock")
        workflow_status.write_json(self.project / "sources.json", [{
            "id": "s", "file": "media/a.mp4", "transcript_file": "transcripts/s.json",
        }])
        events = []
        def fake_run(command, **_kwargs):
            output = Path(command[command.index("--output_dir") + 1]) / "a.json"
            output.write_text(json.dumps({"segments": [{"words": [{"word": "這是轉錄測試。", "start": 0, "end": 2}]}]}), encoding="utf-8")
            return subprocess.CompletedProcess(command, 0, "", "")
        with mock.patch.object(factory, "_require_program", side_effect=lambda name: f"/fake/{name}"), \
             mock.patch.object(factory, "_to_traditional_chinese", side_effect=lambda value: value), \
             mock.patch.object(factory.subprocess, "run", side_effect=fake_run):
            factory.transcribe(self.project, model="medium", progress=events.append)
        self.assertEqual(events[0]["current"], 1)
        self.assertEqual(events[0]["total"], 1)
        self.assertEqual(events[0]["unit"], "支")


if __name__ == "__main__":
    unittest.main()
