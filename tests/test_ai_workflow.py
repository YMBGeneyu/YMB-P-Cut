import json
import io
import subprocess
import sys
import tempfile
import unittest
import urllib.error
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import ai_workflow
import factory


class FakeClient:
    calls = []
    mode = "normal"

    def __init__(self, api_key):
        self.api_key = api_key

    def complete(self, *, model, messages, schema, name):
        self.calls.append({"model": model, "messages": messages, "schema": schema, "name": name})
        if name == "clip_index":
            ids = schema["properties"]["clips"]["items"]["properties"]["clip_id"]["enum"]
            return {"source_summary": "通用摘要", "clips": [{"clip_id": clip_id, "summary": "忠實摘要", "roles": ["說明"],
                                                               "tags": ["產品"]} for clip_id in ids],
                    "_usage": {"input_tokens": 10}}
        if name == "clip_selection":
            ids = schema["properties"]["candidates"]["items"]["properties"]["clip_id"]["enum"]
            if self.mode == "unknown_selection":
                ids = ["outside-allowlist"]
            return {"summary": "素材摘要", "categories": [{"name": "使用", "reason": "示範"}],
                    "candidates": [{"clip_id": clip_id, "category": "使用", "reason": "可用", "rank": index + 1}
                                   for index, clip_id in enumerate(ids)], "_usage": {"input_tokens": 10}}
        ids = schema["properties"]["versions"]["items"]["properties"]["hook_clip_id"]["enum"]
        if self.mode == "malformed_versions":
            return {"versions": "bad", "shortfall_reason": None}
        if self.mode == "unknown_final":
            ids = ["outside-final-allowlist"]
        body = ids[1:2]
        if self.mode == "duplicate_clip":
            body = [ids[0]]
        if self.mode == "short_video":
            body = []
        claims = [] if self.mode == "missing_claim" else ["C001"]
        return {"versions": [{"core_theme_id": "T1", "hypothesis": "清楚呈現使用情境", "hook_clip_id": ids[0],
                              "body_clip_ids": body, "claim_ids": claims, "reason": "逐字稿有足夠脈絡"}],
                "shortfall_reason": None, "_usage": {"output_tokens": 20}}


class AIWorkflowTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.product = Path(self.temporary.name)
        for directory in ("media", "transcripts", "plans"):
            (self.product / directory).mkdir()
        self.write("sources.json", [{"id": "source-a", "file": "media/a.mp4", "transcript_file": "transcripts/a.json"}])
        self.write("transcripts/a.json", [
            {"start": 0, "end": 4, "text": "這是產品的第一段原音", "approved": False, "boundary_reason": "whisper_segment"},
            {"start": 4, "end": 8, "text": "這是產品的第二段原音", "approved": False, "boundary_reason": "whisper_segment"},
            {"start": 8, "end": 12, "text": "不會被選到的片段", "approved": False, "boundary_reason": "whisper_segment"},
        ])
        self.write("config.json", {"product_id": "demo", "theme": {"name": "原設定", "keywords": ["產品"]},
                                   "target_seconds": 20, "count": 1, "cta": "原 CTA", "font_file": None,
                                   "font_family": None, "music_file": None, "music_volume": .1})
        (self.product / "media/a.mp4").write_bytes(b"not-read-without-images")
        self.brief = {"brand": "品牌", "product_id": "demo", "product_name": "產品", "ta": "成人",
                      "theme": "使用方式", "direction": "清楚", "cta": "立即了解", "target_seconds": 10,
                      "count": 1, "approved_claims": ["容易使用"], "forbidden_claims": ["療效"],
                      "allowed_source_ids": ["source-a"], "include_images": False, "max_requests": 3}
        FakeClient.calls = []
        FakeClient.mode = "normal"

    def tearDown(self):
        self.temporary.cleanup()

    def write(self, relative, value):
        (self.product / relative).write_text(json.dumps(value, ensure_ascii=False), encoding="utf-8")

    def test_nonobject_http_payload_rejected(self):
        client = ai_workflow.OpenAIClient("secret", opener=lambda *a, **k: io.BytesIO(b"[]"))
        with self.assertRaisesRegex(ai_workflow.AIError, "object"):
            client.complete(model="test", messages=[], schema={}, name="test")

    def test_forbidden_cta_case_insensitive(self):
        brief = dict(self.brief, cta="BUY NOW", forbidden_claims=["buy now"])
        with mock.patch.object(ai_workflow, "client_factory", FakeClient):
            path = ai_workflow.plan_with_ai(self.product, brief, "secret", "test", True)
        self.assertEqual(ai_workflow.load_draft(path)["versions"], [])

    def test_response_cannot_replace_generated_version_id(self):
        class ExtraIdClient(FakeClient):
            def complete(self, **kwargs):
                result = super().complete(**kwargs)
                for item in result.get("versions", []):
                    item["id"] = "untrusted-id"
                return result
        with mock.patch.object(ai_workflow, "client_factory", ExtraIdClient):
            path = ai_workflow.plan_with_ai(self.product, self.brief, "secret", "test", True)
        self.assertEqual(ai_workflow.load_draft(path)["versions"][0]["id"], "V001")

    def test_cache_distinguishes_image_payload(self):
        client = mock.Mock()
        client.complete.return_value = {"ok": True}
        budget = {"used": 0, "maximum": 5}
        for messages in ([{"text": "same"}], [{"text": "same", "image": "a"}], [{"text": "same", "image": "a"}]):
            ai_workflow._cache_call(self.product, client, "test", None, {}, "same", messages, {}, "index", budget)
        self.assertEqual(client.complete.call_count, 2)

    def test_empty_source_scope_is_rejected(self):
        with self.assertRaisesRegex(ai_workflow.AIError, "明確選擇"):
            ai_workflow._validate_brief(dict(self.brief, allowed_source_ids=[]))

    def test_forbidden_spoken_text_blocks_version(self):
        brief = dict(self.brief, forbidden_claims=["第一段原音"])
        with mock.patch.object(ai_workflow, "client_factory", FakeClient):
            path = ai_workflow.plan_with_ai(self.product, brief, "secret", "gpt-test", True)
        draft=ai_workflow.load_draft(path)
        self.assertEqual(draft["versions"], [])
        self.assertEqual(draft["rejected_versions"][0]["reason"],"forbidden_term")

    def test_missing_claim_records_rejection_reason(self):
        FakeClient.mode="missing_claim"
        with mock.patch.object(ai_workflow,"client_factory",FakeClient):
            path=ai_workflow.plan_with_ai(self.product,self.brief,"secret","gpt-test",True)
        draft=ai_workflow.load_draft(path)
        self.assertEqual(draft["versions"],[])
        self.assertEqual(draft["rejected_versions"][0]["reason"],"claim_missing")

    def test_overlapping_candidate_records_ratio_and_reason(self):
        class OverlapClient(FakeClient):
            def complete(self,**kwargs):
                result=super().complete(**kwargs)
                if kwargs["name"]=="video_versions":
                    second=dict(result["versions"][0]);second["hypothesis"]="另一個測試假設"
                    result["versions"].append(second)
                return result
        with mock.patch.object(ai_workflow,"client_factory",OverlapClient):
            path=ai_workflow.plan_with_ai(self.product,dict(self.brief,count=2),"secret","gpt-test",True)
        draft=ai_workflow.load_draft(path)
        self.assertEqual(len(draft["versions"]),1)
        rejected=next(item for item in draft["rejected_versions"] if item["reason"]=="source_overlap")
        self.assertEqual(rejected["overlap_ratio"],1.0)

    def test_cloud_consent_is_required_before_client_creation(self):
        with mock.patch.object(ai_workflow, "client_factory", side_effect=AssertionError("must not construct client")):
            with self.assertRaisesRegex(ai_workflow.AIError, "尚未允許雲端"):
                ai_workflow.plan_with_ai(self.product, self.brief, "secret", "gpt-test", False)

    def test_mocked_ai_plan_and_approval_use_exact_transcript_records(self):
        progress = []
        with mock.patch.object(ai_workflow, "client_factory", FakeClient):
            draft_path = ai_workflow.plan_with_ai(self.product, self.brief, "secret-not-persisted", "gpt-test", True,
                                                  progress.append)
        draft = ai_workflow.load_draft(draft_path)
        self.assertEqual(draft["status"], "draft")
        self.assertEqual(draft["model"], "gpt-test")
        self.assertEqual(draft["request_count"], 3)
        self.assertEqual(draft["cloud_scope"], {"transcripts": True, "sample_frames": False, "frame_count": 0})
        self.assertNotIn("secret-not-persisted", draft_path.read_text(encoding="utf-8"))
        self.assertEqual(len(draft["versions"]), 1)
        plan_path = ai_workflow.approve_draft(self.product, draft_path, [draft["versions"][0]["id"]])
        plan = json.loads(plan_path.read_text(encoding="utf-8"))
        self.assertEqual(plan["versions"][0]["cta"], "立即了解")
        self.assertEqual([item["text"] for item in plan["versions"][0]["sequence"]],
                         ["這是產品的第一段原音", "這是產品的第二段原音"])
        transcript = json.loads((self.product / "transcripts/a.json").read_text(encoding="utf-8"))
        self.assertEqual([item["approved"] for item in transcript], [True, True, False])
        self.assertEqual(ai_workflow.load_draft(draft_path)["status"], "approved")
        self.assertTrue(progress)

    def test_approval_rejects_stale_transcript_snapshot(self):
        with mock.patch.object(ai_workflow, "client_factory", FakeClient):
            draft_path = ai_workflow.plan_with_ai(self.product, self.brief, "secret", "gpt-test", True)
        transcript = json.loads((self.product / "transcripts/a.json").read_text(encoding="utf-8"))
        transcript[0]["text"] = "已改過"
        self.write("transcripts/a.json", transcript)
        with self.assertRaisesRegex(ai_workflow.AIError, "snapshot"):
            ai_workflow.approve_draft(self.product, draft_path, ["V001"])

    def test_cache_avoids_repeat_api_requests(self):
        with mock.patch.object(ai_workflow, "client_factory", FakeClient):
            first = ai_workflow.plan_with_ai(self.product, self.brief, "secret", "gpt-test", True)
            second = ai_workflow.plan_with_ai(self.product, self.brief, "another-secret", "gpt-test", True)
        self.assertEqual(ai_workflow.load_draft(first)["request_count"], 3)
        self.assertEqual(ai_workflow.load_draft(second)["request_count"], 0)
        self.assertEqual(ai_workflow.load_draft(second)["cache_hits"], 3)
        self.assertEqual(len(FakeClient.calls), 3)

    def test_request_limit_reports_needed_count(self):
        brief = dict(self.brief, max_requests=1)
        with mock.patch.object(ai_workflow, "client_factory", FakeClient):
            with self.assertRaisesRegex(ai_workflow.AIError, "max_requests"):
                ai_workflow.plan_with_ai(self.product, brief, "secret", "gpt-test", True)
        self.assertTrue(any((self.product / ".ai_cache").glob("*.json")))

    def test_final_candidate_allowlist_is_enforced(self):
        FakeClient.mode = "unknown_final"
        with mock.patch.object(ai_workflow, "client_factory", FakeClient):
            with self.assertRaisesRegex(ai_workflow.AIError, "final candidate allowlist"):
                ai_workflow.plan_with_ai(self.product, self.brief, "secret", "gpt-test", True)

    def test_duplicate_clip_in_one_version_is_removed_before_validation(self):
        FakeClient.mode = "duplicate_clip"
        with mock.patch.object(ai_workflow, "client_factory", FakeClient):
            path=ai_workflow.plan_with_ai(self.product, self.brief, "secret", "gpt-test", True)
        version=ai_workflow.load_draft(path)["rejected_versions"][0]["version"]
        self.assertEqual(len([version["hook_clip_id"],*version["body_clip_ids"]]),1)
        self.assertIn("重複引用",version["warnings"][0])

    def test_malformed_provider_output_becomes_aierror(self):
        FakeClient.mode = "malformed_versions"
        with mock.patch.object(ai_workflow, "client_factory", FakeClient):
            with self.assertRaisesRegex(ai_workflow.AIError, "格式錯誤"):
                ai_workflow.plan_with_ai(self.product, self.brief, "secret", "gpt-test", True)

    def test_too_short_version_is_rejected_below_seventy_percent(self):
        FakeClient.mode = "short_video"
        with mock.patch.object(ai_workflow, "client_factory", FakeClient):
            draft_path = ai_workflow.plan_with_ai(self.product, self.brief, "secret", "gpt-test", True)
        draft = ai_workflow.load_draft(draft_path)
        self.assertEqual(draft["versions"], [])
        self.assertEqual(draft["rejected_versions"][0]["reason"], "duration_too_short")

    def test_one_bad_outline_is_rejected_without_stopping_other_version(self):
        class OneBadOutlineClient(FakeClient):
            def complete(self, **kwargs):
                result = super().complete(**kwargs)
                if kwargs["name"] == "video_versions":
                    bad = dict(result["versions"][0])
                    bad["hypothesis"] = "格式錯誤的候選版本"
                    bad["outline"] = [{"role": "角色錯誤", "intent": "錯誤"}]
                    result["versions"].append(bad)
                return result
        with mock.patch.object(ai_workflow, "client_factory", OneBadOutlineClient):
            path = ai_workflow.plan_with_ai(self.product, dict(self.brief, count=2), "secret", "outline-test", True)
        draft = ai_workflow.load_draft(path)
        self.assertEqual(len(draft["versions"]), 1)
        rejected = next(item for item in draft["rejected_versions"] if item["reason"] == "outline_invalid")
        self.assertIn("五格大綱", rejected["reason_text"])

    def test_program_supplies_duration_budget_and_explicit_exclusions(self):
        with mock.patch.object(ai_workflow, "client_factory", FakeClient):
            ai_workflow.plan_with_ai(self.product, self.brief, "secret", "prompt-test", True)
        selection_prompt = next(call["messages"][1]["content"][0]["text"] for call in FakeClient.calls
                                if call["name"] == "clip_selection")
        version_prompt = next(call["messages"][1]["content"][0]["text"] for call in FakeClient.calls
                              if call["name"] == "video_versions")
        self.assertIn("導購、價格、抽獎、遊戲、寒暄或節日", selection_prompt)
        self.assertIn("duration_budget=", version_prompt)
        self.assertIn("不要自行推測或重算", version_prompt)

    def test_http_error_redacts_api_key(self):
        secret = "sk-super-secret"
        error = urllib.error.HTTPError(ai_workflow.API_URL, 401, "unauthorized", {},
                                      io.BytesIO(f'{{"error":"bad {secret}"}}'.encode()))

        def fail(_request, timeout):
            raise error

        client = ai_workflow.OpenAIClient(secret, opener=fail)
        with self.assertRaises(ai_workflow.AIError) as caught:
            client.complete(model="gpt-test", messages=[], schema={}, name="test")
        self.assertNotIn(secret, str(caught.exception))
        self.assertIn("[REDACTED]", str(caught.exception))

    def test_music_file_must_exist_inside_product(self):
        with mock.patch.object(ai_workflow, "client_factory", side_effect=AssertionError("must validate first")):
            with self.assertRaisesRegex(ai_workflow.AIError, "找不到 brief.music_file"):
                ai_workflow.plan_with_ai(self.product, dict(self.brief, music_file="brand/missing.wav"),
                                         "secret", "gpt-test", True)
            with self.assertRaisesRegex(ai_workflow.AIError, "不可離開產品資料夾"):
                ai_workflow.plan_with_ai(self.product, dict(self.brief, music_file="../outside.wav"),
                                         "secret", "gpt-test", True)

    def test_mock_ai_draft_approve_and_real_ffmpeg_render_with_brief_music(self):
        ffmpeg = factory._require_program("ffmpeg")
        media = self.product / "media/a.mp4"
        music = self.product / "brand/music.wav"
        music.parent.mkdir()
        subprocess.run([
            ffmpeg, "-hide_banner", "-loglevel", "error", "-y", "-f", "lavfi", "-i",
            "color=c=blue:s=640x360:r=30:d=12", "-c:v", "libx264", "-pix_fmt", "yuv420p", "-an", str(media),
        ], check=True, capture_output=True, text=True)
        subprocess.run([
            ffmpeg, "-hide_banner", "-loglevel", "error", "-y", "-f", "lavfi", "-i",
            "sine=frequency=220:sample_rate=48000:duration=12", "-c:a", "pcm_s16le", str(music),
        ], check=True, capture_output=True, text=True)
        self.write("transcripts/a.json", [
            {"start": 0, "end": 4, "text": "Product demonstration one.", "approved": False, "boundary_reason": "punctuation"},
            {"start": 4, "end": 8, "text": "Product demonstration two.", "approved": False, "boundary_reason": "punctuation"},
            {"start": 8, "end": 12, "text": "Unused source material.", "approved": False, "boundary_reason": "punctuation"},
        ])
        brief = dict(self.brief, cta="Learn more", music_file="brand/music.wav")
        with mock.patch.object(ai_workflow, "client_factory", FakeClient):
            draft_path = ai_workflow.plan_with_ai(self.product, brief, "mock-only-key", "mock-model", True)
        plan_path = ai_workflow.approve_draft(self.product, draft_path, ["V001"])
        plan = json.loads(plan_path.read_text(encoding="utf-8"))
        self.assertEqual(plan["settings"]["music_file"], "brand/music.wav")
        manifest_path = factory.render(self.product.resolve(), plan_path.relative_to(self.product.resolve()).as_posix())
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        self.assertEqual(manifest["videos"][0]["status"], "rendered")
        output = self.product / manifest["videos"][0]["output_file"]
        self.assertTrue(output.is_file())
        self.assertGreater(output.stat().st_size, 0)


if __name__ == "__main__":
    unittest.main()
