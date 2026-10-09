import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT=Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:sys.path.insert(0,str(ROOT))
import ai_workflow


class CountingClient:
    calls=[]
    def __init__(self,_key):pass
    def complete(self,*,model,messages,schema,name):
        if name=="clip_index": ids=schema["properties"]["clips"]["items"]["properties"]["clip_id"]["enum"]
        elif name=="clip_selection": ids=schema["properties"]["candidates"]["items"]["properties"]["clip_id"]["enum"]
        else: ids=schema["properties"]["versions"]["items"]["properties"]["hook_clip_id"]["enum"]
        CountingClient.calls.append((name,tuple(ids)))
        if name=="clip_index":return {"source_summary":"摘要","clips":[{"clip_id":x,"summary":"摘要","roles":[],"tags":[]} for x in ids],"_usage":{}}
        if name=="clip_selection":return {"summary":"摘要","categories":[],"candidates":[{"clip_id":x,"category":"素材","reason":"相關","rank":i+1} for i,x in enumerate(ids)],"_usage":{}}
        return {"versions":[{"core_theme_id":"T","hypothesis":"假設","hook_clip_id":ids[0],"body_clip_ids":[ids[1]],"claim_ids":["C001"],"reason":"適合"}],"shortfall_reason":None,"_usage":{}}


class CacheRound2Tests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory(); self.product=Path(self.temp.name).resolve()
        for name in ("media","transcripts","plans"):(self.product/name).mkdir()
        self.write("sources.json",[
            {"id":"a","file":"media/a.mp4","transcript_file":"transcripts/a.json"},
            {"id":"b","file":"media/b.mp4","transcript_file":"transcripts/b.json"},])
        for source in ("a","b"):
            (self.product/f"media/{source}.mp4").write_bytes(b"unused")
            self.write(f"transcripts/{source}.json",[{"start":0,"end":4,"text":f"{source} one","approved":False,"boundary_reason":"whisper_segment"},{"start":4,"end":8,"text":f"{source} two","approved":False,"boundary_reason":"whisper_segment"}])
        self.write("config.json",{"product_id":"demo","theme":{"name":"x","keywords":["x"]},"target_seconds":8,"count":1,"cta":"More","font_file":None,"font_family":None,"music_file":None,"music_volume":.1})
        self.base={"brand":"Brand","product_id":"demo","product_name":"Product","ta":"Adults","theme":"Use","direction":"Clear","cta":"More","target_seconds":8,"count":1,"approved_claims":["Easy"],"forbidden_claims":[],"include_images":False,"max_requests":20,"music_file":None,"layout":"center_crop"}
        CountingClient.calls=[]
    def tearDown(self):self.temp.cleanup()
    def write(self,name,value):(self.product/name).write_text(json.dumps(value),encoding="utf-8")
    def plan(self,sources,**changes):
        brief=dict(self.base,allowed_source_ids=sources,**changes)
        with mock.patch.object(ai_workflow,"client_factory",CountingClient):return ai_workflow.plan_with_ai(self.product,brief,"key","model",True)

    def test_a_then_ab_then_a_reuses_per_source_index_and_selection(self):
        self.plan(["a"]); self.assertEqual(len(CountingClient.calls),3)
        self.plan(["a","b"]); self.assertEqual(len(CountingClient.calls),6)
        self.plan(["a"]); self.assertEqual(len(CountingClient.calls),6)
        index_calls=[ids for name,ids in CountingClient.calls if name=="clip_index"]
        self.assertEqual(index_calls,[("a-C0001","a-C0002"),("b-C0001","b-C0002")])

    def test_changing_one_source_invalidates_only_that_source_and_final(self):
        self.plan(["a","b"]); self.assertEqual(len(CountingClient.calls),5)
        transcript=json.loads((self.product/"transcripts/b.json").read_text()); transcript[0]["text"]="b changed"
        self.write("transcripts/b.json",transcript); self.plan(["a","b"])
        new=CountingClient.calls[5:]
        self.assertEqual([name for name,_ids in new],["clip_index","clip_selection","video_versions"])
        self.assertTrue(all(all(clip.startswith("b-") for clip in ids) for name,ids in new[:2]))

    def test_needs_review_skips_without_reindex_and_status_is_snapshotted(self):
        transcript=json.loads((self.product/"transcripts/a.json").read_text())
        transcript[0]["needs_review"]=True; self.write("transcripts/a.json",transcript)
        brief=ai_workflow._validate_brief(dict(self.base,allowed_source_ids=["a"]))
        clips,hashes,_=ai_workflow._load_clips(self.product,brief)
        self.assertEqual([clip["id"] for clip in clips],["a-C0002"])
        transcript[0]["needs_review"]=False; self.write("transcripts/a.json",transcript)
        _clips,changed,_=ai_workflow._load_clips(self.product,brief)
        self.assertNotEqual(hashes,changed)

    def test_layout_validation_and_plan_setting(self):
        with self.assertRaisesRegex(ai_workflow.AIError,"layout"):ai_workflow._validate_brief(dict(self.base,allowed_source_ids=["a"],layout="stretch"))
        draft=self.plan(["a"]); plan=ai_workflow.approve_draft(self.product,draft,["V001"])
        self.assertEqual(json.loads(plan.read_text())["settings"]["layout"],"center_crop")


if __name__=="__main__":unittest.main()
