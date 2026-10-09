import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:sys.path.insert(0,str(ROOT))

import ai_workflow
import compare_planning_models
import factory
import transcript_tools
import workflow_status


class Phase2QualityTests(unittest.TestCase):
    def test_real_turbo_json_segments_at_whisper_boundaries(self):
        paths=sorted(ROOT.glob("setup_check/phase2-transcription-benchmark*/large-v3-turbo-mlx-warm/*.json"))
        if not paths:self.skipTest("本機沒有 Phase 2 turbo benchmark JSON")
        payload=json.loads(paths[0].read_text(encoding="utf-8"));raw=payload["segments"]
        rows=factory._whisper_transcript_segments(raw)
        durations=[row["end"]-row["start"] for row in rows]
        self.assertGreaterEqual(sum(3<=value<=15 for value in durations)/len(durations),0.80)
        self.assertGreaterEqual(sum(2<=value<=5 for value in durations),5)
        word_starts={round(float(word["start"]),3) for segment in raw for word in segment.get("words",[])}
        word_ends={round(float(word["end"]),3) for segment in raw for word in segment.get("words",[])}
        self.assertTrue(all(row["start"] in word_starts and row["end"] in word_ends for row in rows))

    def test_prefilter_additions_and_greeting_false_positive(self):
        for word in ("母親節","父親節","買一送一","下單","免運","折扣碼","限時","直播價"):
            self.assertTrue(ai_workflow._is_excluded_clip(f"現在{word}喔"),word)
        self.assertTrue(ai_workflow._is_excluded_clip("大家好，歡迎各位觀眾朋友"))
        self.assertFalse(ai_workflow._is_excluded_clip("大家好，益生菌活著到腸道才有用"))

    def test_legacy_transcript_without_boundary_cannot_be_hook(self):
        self.assertFalse(ai_workflow._semantic_complete({"duration":4,"text":"舊逐字稿"}))
        self.assertTrue(ai_workflow._semantic_complete({"duration":4,"text":"新逐字稿","boundary_reason":"whisper_segment"}))

    def test_review_segments_are_source_usable_and_ai_still_skips_them(self):
        self.assertTrue(workflow_status.source_state_usable("2 段需處理"))
        with tempfile.TemporaryDirectory() as value:
            root=Path(value).resolve();(root/"transcripts").mkdir();(root/"media").mkdir()
            (root/"media/a.mp4").write_bytes(b"x")
            (root/"sources.json").write_text(json.dumps([{"id":"s","file":"media/a.mp4","transcript_file":"transcripts/a.json"}]))
            (root/"transcripts/a.json").write_text(json.dumps([
                {"start":0,"end":4,"text":"正常句子。","approved":False,"boundary_reason":"punctuation"},
                {"start":4,"end":20,"text":"異常長句","approved":False,"needs_review":True},]))
            brief={"brand":"b","product_id":"p","product_name":"p","ta":"t","theme":"x","direction":"d","cta":"c","target_seconds":8,"count":1,"approved_claims":[],"forbidden_claims":[],"allowed_source_ids":["s"],"include_images":False,"max_requests":3}
            clips,_,_=ai_workflow._load_clips(root,ai_workflow._validate_brief(brief))
            self.assertEqual([item["id"] for item in clips],["s-C0001"])

    def test_variant_repetition_and_low_words_per_minute_are_detected(self):
        rows=[{"start":0,"end":60,"text":"法定人數不足！"},{"start":60,"end":120,"text":"法定人數不足了"},{"start":120,"end":180,"text":"法定人數不足喔"}]
        result=workflow_status.transcript_quality(rows)
        self.assertTrue(result["suspicious"])
        self.assertIn("法定人數不足",result["frequent_phrase"])
        self.assertTrue(any("每分鐘有效字數" in reason for reason in result["reasons"]))

    def test_glossary_applies_all_and_keeps_backup(self):
        with tempfile.TemporaryDirectory() as value:
            root=Path(value);(root/"transcripts").mkdir()
            (root/"sources.json").write_text(json.dumps([{"id":"s","transcript_file":"transcripts/a.json"}]))
            path=root/"transcripts/a.json";path.write_text(json.dumps([{"start":0,"end":4,"text":"一生菌適合運期"}],ensure_ascii=False))
            transcript_tools.save_glossary(root,{"一生菌":"益生菌","運期":"孕期"})
            result=transcript_tools.apply_to_project(root)
            self.assertEqual(result["replacements"],2)
            self.assertEqual(json.loads(path.read_text())[0]["text"],"益生菌適合孕期")
            self.assertEqual(len(list((root/"transcripts/backups").glob("*.json"))),1)

    def test_words_cut_at_pause_without_splitting_word(self):
        words=[{"word":"益生菌","start":0,"end":1},{"word":"活著","start":1.1,"end":3.2},{"word":"才有用。","start":3.7,"end":6.7}]
        rows=factory._whisper_transcript_segments([{"words":words}])
        self.assertEqual([row["text"] for row in rows],["益生菌活著","才有用。"])
        self.assertEqual(rows[0]["boundary_reason"],"pause")

    def test_hook_card_ass_uses_first_three_seconds(self):
        with tempfile.TemporaryDirectory() as value:
            path=Path(value)/"a.ass"
            factory._write_ass(path,[{"duration":4,"text":"益生菌活著才有用。"}],"了解更多","Arial",opening_card="活著才有用",hook_card_size=80)
            text=path.read_text()
            self.assertIn("Style: HookCard,Arial,80",text)
            self.assertIn("0:00:03.00,HookCard",text)

    def test_mock_plan_has_five_cells_short_hook_and_grounded_card(self):
        class Client:
            def __init__(self,_key):pass
            def complete(self,*,schema,name,**_kwargs):
                if name=="clip_index":
                    ids=schema["properties"]["clips"]["items"]["properties"]["clip_id"]["enum"]
                    return {"source_summary":"摘要","clips":[{"clip_id":item,"summary":"益生菌摘要","roles":[],"tags":[]} for item in ids],"_usage":{}}
                if name=="clip_selection":
                    ids=schema["properties"]["candidates"]["items"]["properties"]["clip_id"]["enum"]
                    return {"summary":"摘要","categories":[],"candidates":[{"clip_id":item,"category":"解說","reason":"切題","rank":i+1} for i,item in enumerate(ids)],"_usage":{}}
                ids=schema["properties"]["versions"]["items"]["properties"]["hook_clip_id"]["enum"]
                return {"versions":[{"core_theme_id":"T","hypothesis":"活著到腸道","hook_clip_id":ids[0],"body_clip_ids":[ids[1]],"claim_ids":[],"reason":"切題"}],"shortfall_reason":None,"_usage":{}}
        with tempfile.TemporaryDirectory() as value:
            root=Path(value);(root/"media").mkdir();(root/"transcripts").mkdir();(root/"plans").mkdir()
            (root/"media/a.mp4").write_bytes(b"x")
            (root/"sources.json").write_text(json.dumps([{"id":"s","file":"media/a.mp4","transcript_file":"transcripts/a.json"}]))
            (root/"transcripts/a.json").write_text(json.dumps([
                {"start":0,"end":4,"text":"益生菌活著才有用。","approved":False,"boundary_reason":"punctuation"},
                {"start":4,"end":8,"text":"這樣才能到達腸道。","approved":False,"boundary_reason":"punctuation"}],ensure_ascii=False))
            brief={"brand":"品牌","product_id":"p","product_name":"益生菌","ta":"成人","theme":"益生菌活著到腸道才有用","direction":"解說","cta":"了解更多","target_seconds":8,"count":1,"approved_claims":[],"forbidden_claims":[],"allowed_source_ids":["s"],"include_images":False,"max_requests":3}
            with mock.patch.object(ai_workflow,"client_factory",Client):path=ai_workflow.plan_with_ai(root,brief,"x","mock",True)
            version=ai_workflow.load_draft(path)["versions"][0]
            self.assertEqual([item["role"] for item in version["outline"]],list(ai_workflow.STORY_ROLES))
            self.assertEqual(len(version["cell_assignments"]),5)
            self.assertLessEqual(len(version["opening_card"]),16)
            self.assertLessEqual(version["content_seconds"],8)

    def test_model_comparison_requires_manual_api_opt_in(self):
        with self.assertRaisesRegex(ValueError,"--allow-api"):
            compare_planning_models.compare(Path("."),{},["a","b"],"secret")

    def test_model_comparison_mock_writes_three_script_table_without_network(self):
        with tempfile.TemporaryDirectory() as value:
            root=Path(value);(root/"plans").mkdir()
            def planner(*,project,brief,model,**_kwargs):
                path=project/"plans"/f"{model}.json"
                path.write_text(json.dumps({"clips":[],"versions":[{"reason":f"{model} 切題"} for _ in range(brief["count"])],"usage":[{"input_tokens":100,"output_tokens":20}]}))
                return path
            output=compare_planning_models.compare(root,{"count":9},["small","strong"],"mock",planner=planner,rates={"small":(1,2),"strong":(3,4)})
            text=output.read_text(encoding="utf-8-sig")
            self.assertIn("small 切題",text);self.assertIn("3",text);self.assertIn("estimated_cost_usd",text)

    def test_render_result_summary_reports_partial_success(self):
        result=workflow_status.render_result_summary([{"status":"rendered"},{"status":"failed"}])
        self.assertEqual(result["text"],"成功 1 支、失敗 1 支")


if __name__=="__main__":unittest.main()
