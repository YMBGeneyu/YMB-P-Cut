import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT=Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:sys.path.insert(0,str(ROOT))
import ai_workflow


class RevisionClient:
    calls=0
    def __init__(self,_key):pass
    def complete(self,*,model,messages,schema,name):
        RevisionClient.calls+=1
        if name=="clip_index":
            ids=schema["properties"]["clips"]["items"]["properties"]["clip_id"]["enum"]
            return {"source_summary":"摘要","clips":[{"clip_id":x,"summary":"摘要","roles":["說明"],"tags":["產品"]} for x in ids],"_usage":{}}
        if name=="clip_selection":
            ids=schema["properties"]["candidates"]["items"]["properties"]["clip_id"]["enum"]
            return {"summary":"摘要","categories":[],"candidates":[{"clip_id":x,"category":"產品","reason":"相關","rank":i+1} for i,x in enumerate(ids)],"_usage":{}}
        ids=schema["properties"]["versions"]["items"]["properties"]["hook_clip_id"]["enum"]
        return {"versions":[{"core_theme_id":"T1","hypothesis":"測試假設","hook_clip_id":ids[0],"body_clip_ids":[ids[1]],"claim_ids":["C001"],"reason":"素材相符"}],"shortfall_reason":None,"_usage":{}}


class AIRevisionTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory(); self.product=Path(self.temp.name)
        for name in ("media","transcripts","plans"):(self.product/name).mkdir()
        self.write("sources.json",[{"id":"s1","file":"media/a.mp4","transcript_file":"transcripts/a.json"}])
        self.write("transcripts/a.json",[{"start":0,"end":4,"text":"第一段產品介紹","approved":False,"boundary_reason":"whisper_segment"},{"start":4,"end":8,"text":"第二段使用說明","approved":False,"boundary_reason":"whisper_segment"}])
        self.write("config.json",{"product_id":"demo","theme":{"name":"x","keywords":["x"]},"target_seconds":8,"count":1,"cta":"了解更多","font_file":None,"font_family":None,"music_file":None,"music_volume":.1})
        (self.product/"media/a.mp4").write_bytes(b"unused")
        self.brief={"brand":"品牌","product_id":"demo","product_name":"產品","ta":"成人","theme":"使用","direction":"清楚","cta":"了解更多","target_seconds":8,"count":1,"approved_claims":["容易使用"],"forbidden_claims":[],"allowed_source_ids":["s1"],"include_images":False,"max_requests":3,"music_file":None}
        RevisionClient.calls=0
    def tearDown(self):self.temp.cleanup()
    def write(self,name,value):(self.product/name).write_text(json.dumps(value,ensure_ascii=False),encoding="utf-8")
    def drafts(self):
        with mock.patch.object(ai_workflow,"client_factory",RevisionClient):
            return (ai_workflow.plan_with_ai(self.product,self.brief,"k","model",True),ai_workflow.plan_with_ai(self.product,self.brief,"k","model",True))

    def test_approval_metadata_keeps_cache_and_sibling_draft_valid(self):
        first,second=self.drafts(); self.assertEqual(RevisionClient.calls,3)
        plan_a=ai_workflow.approve_draft(self.product,first,["V001"])
        plan_b=ai_workflow.approve_draft(self.product,second,["V001"])
        id_a=json.loads(plan_a.read_text())["versions"][0]["video_id"]
        id_b=json.loads(plan_b.read_text())["versions"][0]["video_id"]
        self.assertNotEqual(id_a,id_b)
        self.assertRegex(id_a,r"^demo-\d{8}-[0-9a-f]{32}-001$")

    def test_time_change_still_invalidates_snapshot(self):
        first,_=self.drafts(); transcript=json.loads((self.product/"transcripts/a.json").read_text())
        transcript[0]["end"]=3.5; self.write("transcripts/a.json",transcript)
        with self.assertRaisesRegex(ai_workflow.AIError,"snapshot"):ai_workflow.approve_draft(self.product,first,["V001"])

    def test_tampered_draft_clip_and_version_are_rejected(self):
        first,_=self.drafts(); draft=json.loads(first.read_text()); draft["clips"][0]["text"]="竄改"
        first.write_text(json.dumps(draft,ensure_ascii=False),encoding="utf-8")
        with self.assertRaisesRegex(ai_workflow.AIError,"clip 內容"):ai_workflow.approve_draft(self.product,first,["V001"])
        second=self.drafts()[0]; draft=json.loads(second.read_text()); draft["versions"][0]["content_seconds"]=999
        second.write_text(json.dumps(draft,ensure_ascii=False),encoding="utf-8")
        with self.assertRaisesRegex(ai_workflow.AIError,"片長資料"):ai_workflow.approve_draft(self.product,second,["V001"])


if __name__=="__main__":unittest.main()
