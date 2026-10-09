import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import ai_workflow
import workflow_status


class Phase23Tests(unittest.TestCase):
    def test_cards_require_shared_phrase_and_block_new_quantity_or_comparison_claims(self):
        self.assertFalse(ai_workflow._grounded_card("標很多億不等於有用", ["這段只介紹產品內容"]))
        self.assertFalse(ai_workflow._grounded_card("比益生菌更強", ["益生菌需要後生元保護"]))
        repaired, note = ai_workflow._repair_opening_card("比益生菌更強", "益生菌需要後生元保護")
        self.assertNotEqual(repaired, "比益生菌更強")
        self.assertIsNotNone(note)

    def test_sequence_is_time_sorted_and_short_clip_gets_adjacent_companion(self):
        clips = {
            "late": {"source_id": "s", "start": 10.0, "end": 14.0, "duration": 4.0},
            "early": {"source_id": "s", "start": 0.0, "end": 4.0, "duration": 4.0},
            "short": {"source_id": "s", "start": 20.0, "end": 22.0, "duration": 2.0},
            "next": {"source_id": "s", "start": 22.1, "end": 25.1, "duration": 3.0},
        }
        self.assertEqual(ai_workflow._ordered_sequence(["late", "early"], clips), ["early", "late"])
        self.assertEqual(ai_workflow._ordered_sequence(["short"], clips), ["short", "next"])

    def test_hook_rejects_filler_ellipsis_and_missing_topic_term(self):
        brief = {"product_name": "倍清芯", "theme": "黑種草籽油、納豆激酶", "product_terms": ["苦瓜"]}
        base = {"duration": 4.0, "boundary_reason": "whisper_segment"}
        self.assertFalse(ai_workflow._hook_is_usable({**base, "text": "但是黑種草籽油很重要"}, brief))
        self.assertFalse(ai_workflow._hook_is_usable({**base, "text": "黑種草籽油...它...其實...很好"}, brief))
        self.assertFalse(ai_workflow._hook_is_usable({**base, "text": "這個東西真的很好"}, brief))
        self.assertFalse(ai_workflow._hook_is_usable({**base, "duration": 8.1, "text": "黑種草籽油是今天的重點"}, brief))
        self.assertTrue(ai_workflow._hook_is_usable({**base, "text": "黑種草籽油是今天的重點"}, brief))

    def test_topic_consistency_uses_range_filtered_local_transcript(self):
        with tempfile.TemporaryDirectory() as value:
            root = Path(value); (root / "media").mkdir(); (root / "transcripts").mkdir()
            (root / "media/a.mp4").write_bytes(b"x")
            (root / "sources.json").write_text(json.dumps([{"id":"422","file":"media/a.mp4","transcript_file":"transcripts/a.json"}]))
            (root / "transcripts/a.json").write_text(json.dumps([
                {"start":0,"end":4,"text":"今天聊青汁","boundary_reason":"whisper_segment"},
                {"start":100,"end":104,"text":"黑種草籽油與納豆激酶","boundary_reason":"whisper_segment"}], ensure_ascii=False))
            brief = {"brand":"b","product_id":"p","product_name":"倍清芯","product_terms":["黑種草籽油","納豆激酶"],"ta":"t","theme":"倍清芯：黑種草籽油、納豆激酶","direction":"d","cta":"c","target_seconds":8,"count":1,"approved_claims":[],"forbidden_claims":[],"allowed_source_ids":["422"],"include_images":False,"max_requests":3,"include_ranges":[{"source_id":"422","start":0,"end":5}]}
            result = ai_workflow.topic_consistency(root, brief)
            self.assertTrue(result["suspicious"])
            self.assertEqual(result["message"], "選定時段的內容和主題可能不符")

    def test_planning_counts_separate_clean_warning_and_rejected(self):
        result = workflow_status.planning_counts({"versions":[{"warnings":[]},{"warnings":["check"]}],"rejected_versions":[{}]})
        self.assertEqual(result, {"passed":1,"warned":1,"rejected":1,"usable":2})

    def test_coherence_three_is_rejected(self):
        class Client:
            def __init__(self, _key): pass
            def complete(self, *, schema, name, **_kwargs):
                if name == "clip_index":
                    ids = schema["properties"]["clips"]["items"]["properties"]["clip_id"]["enum"]
                    return {"source_summary":"摘要","clips":[{"clip_id":x,"summary":"黑種草籽油","roles":[],"tags":[]} for x in ids],"_usage":{}}
                if name == "clip_selection":
                    ids = schema["properties"]["candidates"]["items"]["properties"]["clip_id"]["enum"]
                    return {"summary":"摘要","categories":[],"candidates":[{"clip_id":x,"category":"解說","reason":"切題","rank":i+1} for i,x in enumerate(ids)],"_usage":{}}
                ids = schema["properties"]["versions"]["items"]["properties"]["hook_clip_id"]["enum"]
                return {"versions":[{"core_theme_id":"T","hypothesis":"測試","hook_clip_id":ids[0],"body_clip_ids":[ids[1]],"claim_ids":[],"reason":"切題","coherence_score":3,"coherence_reason":"前後跳躍"}],"shortfall_reason":None,"_usage":{}}
        with tempfile.TemporaryDirectory() as value:
            root=Path(value);(root/"media").mkdir();(root/"transcripts").mkdir();(root/"plans").mkdir();(root/"media/a.mp4").write_bytes(b"x")
            (root/"sources.json").write_text(json.dumps([{"id":"s","file":"media/a.mp4","transcript_file":"transcripts/a.json"}]))
            (root/"transcripts/a.json").write_text(json.dumps([
                {"start":0,"end":4,"text":"黑種草籽油是今天重點","boundary_reason":"whisper_segment"},
                {"start":4,"end":8,"text":"黑種草籽油接著說明","boundary_reason":"whisper_segment"}],ensure_ascii=False))
            brief={"brand":"b","product_id":"p","product_name":"倍清芯","product_terms":["黑種草籽油"],"ta":"t","theme":"黑種草籽油","direction":"d","cta":"c","target_seconds":8,"count":1,"approved_claims":[],"forbidden_claims":[],"allowed_source_ids":["s"],"include_images":False,"max_requests":3}
            with mock.patch.object(ai_workflow,"client_factory",Client):path=ai_workflow.plan_with_ai(root,brief,"x","mock",True)
            draft=ai_workflow.load_draft(path)
            self.assertEqual(draft["versions"],[])
            self.assertEqual(draft["rejected_versions"][0]["reason"],"coherence_low")


if __name__ == "__main__": unittest.main()
