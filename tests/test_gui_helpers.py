import importlib.util
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location("video_factory_gui", ROOT / "gui.py")
gui = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(gui)


def valid_values():
    return {"brand":"品牌","product_name":"產品","product_id":"p-1","ta":"上班族","theme":"便利","direction":"示範","cta":"立即了解","target_seconds":"30","count":"12","approved_claims":"核准 A\n\n核准 B","forbidden_claims":"禁語","music_file":""}


class GuiHelperTests(unittest.TestCase):
    def test_glossary_warning_lists_affected_drafts_and_plans(self):
        with patch.object(gui.operator,"affected_drafts",return_value=["plans/a/ai_draft.json","plans/b/plan.json"]):
            text=gui.affected_warning_text(Path("/tmp/product"),["s1"])
        self.assertIn("2 個",text)
        self.assertIn("ai_draft.json",text)
        self.assertIn("plan.json",text)

    def test_layout_choice_persists_as_enum(self):
        values=valid_values()|{"layout":"中央裁切滿版"}
        self.assertEqual(gui.validate_brief(values)["layout"],"center_crop")
        with self.assertRaises(ValueError): gui.validate_brief(valid_values()|{"layout":"tracking"})

    def test_retranscribe_requires_confirmation_and_scoped_ids(self):
        fake=SimpleNamespace(_busy=lambda:False, sources=Mock(), product=Path("/tmp/product"), _refresh_sources=Mock(),_transcribe_done=Mock())
        fake._run=lambda label,work,done: done(work())
        with patch.object(gui,"selected_source_ids",return_value=["s1"]), patch.object(gui.messagebox,"askokcancel",return_value=True), patch.object(gui.factory,"transcribe") as transcribe:
            gui.VideoFactoryApp._retranscribe(fake)
        transcribe.assert_called_once_with(Path("/tmp/product"),source_ids=["s1"],force=True)

    def test_preview_uses_selected_source_midpoint_without_ai(self):
        fake=SimpleNamespace(_busy=lambda:False,
            _version=lambda:{"hook_clip_id":"clip1"},
            draft={"clips":[{"id":"clip1","source_file":"media/a.mp4","start":20,"end":28}]},
            product=Path("/tmp/product"), _open_path=Mock())
        def run(label, work, done): done(work())
        fake._run=run
        with patch.object(gui.factory,"preview_frame",return_value=Path("/tmp/preview.jpg")) as preview:
            gui.VideoFactoryApp._preview_layout(fake)
        preview.assert_called_once_with(Path("/tmp/product"),"media/a.mp4",24.0,layout="blur_fit")
        fake._open_path.assert_called_once_with(Path("/tmp/preview.jpg"))

    def test_zero_version_plan_opens_result_dialog_with_rejection_reason(self):
        with tempfile.TemporaryDirectory() as directory:
            product=Path(directory);(product/"plans").mkdir();(product/"sources.json").write_text("[]",encoding="utf-8")
            draft_path=product/"plans/ai_draft.json";draft={"versions":[],"rejected_versions":[{"hypothesis":"過短版本","reason_text":"片段共 4.0 秒，目標 10 秒太短"}]}
            backend=SimpleNamespace(plan_with_ai=Mock(return_value=draft_path),load_draft=Mock(return_value=draft))
            variable=lambda value:SimpleNamespace(get=lambda:value,set=Mock())
            fake=SimpleNamespace(_busy=lambda:False,_save_brief=lambda quiet:{**valid_values(),"count":1},
                key_var=variable("secret"),allow_cloud=variable(True),include_images=variable(False),remember_var=variable(False),
                sources=Mock(),model_var=variable("mock"),max_requests=variable("3"),product=product,cancel_event=None,
                _backend=lambda:backend,_progress_callback=Mock(),_show_draft=Mock(),_notify=Mock(),_result_dialog=Mock(),
                status=SimpleNamespace(set=Mock()),draft_path=None,draft={})
            fake._run=lambda _label,work,done,_failed=None:done(work())
            with patch.object(gui,"selected_source_ids",return_value=["s"]),patch.object(gui.messagebox,"askokcancel",return_value=True):
                gui.VideoFactoryApp._plan(fake)
            fake._result_dialog.assert_called_once()
            self.assertIn("淘汰 1 支",fake._result_dialog.call_args.args[1])
            self.assertIn("太短",fake._result_dialog.call_args.kwargs["reasons"][0])

    def test_validate_brief_excludes_secrets_and_cloud_consent(self):
        values=valid_values()|{"api_key":"sk-secret","allow_cloud":True,"include_images":True}
        brief=gui.validate_brief(values)
        with tempfile.TemporaryDirectory() as directory:
            path=Path(directory)/"brief.json"; path.write_text(json.dumps(brief),encoding="utf-8")
            self.assertNotIn("sk-secret",path.read_text(encoding="utf-8"))
        self.assertNotIn("allow_cloud",brief); self.assertNotIn("include_images",brief)
        self.assertEqual(brief["approved_claims"],["核准 A","核准 B"])

    def test_validate_brief_ranges_and_id(self):
        for key,value in (("target_seconds",7),("target_seconds",181),("count",0),("count",301),("product_id","bad id")):
            values=valid_values(); values[key]=value
            with self.assertRaises(ValueError): gui.validate_brief(values)

    def test_cloud_scope_is_explicit(self):
        text=gui.cloud_scope_text(["source-a","source-b"],False)
        self.assertIn("2 個",text); self.assertIn("source-a",text); self.assertIn("不含任何畫面",text)
        self.assertNotIn("完整原片",text)

    def test_draft_versions_accepts_current_and_compatible_shape(self):
        self.assertEqual(gui.draft_versions({"versions":[{"id":"v1"}]})[0]["id"],"v1")
        self.assertEqual(gui.draft_versions({"videos":[{"video_id":"v2"}]})[0]["video_id"],"v2")

    def test_draft_path_must_stay_in_current_product(self):
        with tempfile.TemporaryDirectory() as directory:
            root=Path(directory)/"product"; root.mkdir()
            self.assertTrue(gui.path_is_inside(root/"plans"/"draft.json",root))
            self.assertFalse(gui.path_is_inside(Path(directory)/"other"/"draft.json",root))

    def test_validated_plan_is_product_relative_and_requires_versions(self):
        with tempfile.TemporaryDirectory() as directory:
            product=Path(directory)/"product"; plan=product/"plans"/"approved"/"plan.json"
            plan.parent.mkdir(parents=True)
            plan.write_text(json.dumps({"settings":{},"versions":[{"sequence":[{"source_id":"s"}]}]}),encoding="utf-8")
            self.assertEqual(gui.validated_plan_relative(product,plan),"plans/approved/plan.json")
            plan.write_text(json.dumps({"settings":{},"versions":[]}),encoding="utf-8")
            with self.assertRaises(ValueError): gui.validated_plan_relative(product,plan)

    def test_validated_plan_rejects_other_product(self):
        with tempfile.TemporaryDirectory() as directory:
            product=Path(directory)/"product"; other=Path(directory)/"other"/"plans"/"x"/"plan.json"
            other.parent.mkdir(parents=True); other.write_text(json.dumps({"settings":{},"versions":[{"sequence":[{}]}]}),encoding="utf-8")
            with self.assertRaises(ValueError): gui.validated_plan_relative(product,other)

    def test_mock_backend_is_blocked_without_consent(self):
        backend=Mock()
        with tempfile.TemporaryDirectory() as directory, self.assertRaises(ValueError):
            gui.call_ai_backend(backend,product=Path(directory),brief=gui.validate_brief(valid_values()),api_key="secret",model="test",allow_cloud=False,source_ids=["s1"],include_images=False,max_requests=20,progress=lambda _message:None)
        backend.plan_with_ai.assert_not_called()

    def test_mock_backend_receives_only_selected_scope(self):
        backend=Mock()
        with tempfile.TemporaryDirectory() as directory:
            backend.plan_with_ai.return_value=Path(directory)/"draft.json"
            gui.call_ai_backend(backend,product=Path(directory),brief=gui.validate_brief(valid_values()),api_key="secret",model="test",allow_cloud=True,source_ids=["selected"],include_images=False,max_requests=7,progress=lambda _message:None)
        sent=backend.plan_with_ai.call_args.kwargs
        self.assertEqual(sent["brief"]["allowed_source_ids"],["selected"])
        self.assertFalse(sent["brief"]["include_images"]); self.assertEqual(sent["brief"]["max_requests"],7)
        self.assertNotIn("api_key",sent["brief"])

    def test_gui_brief_passes_real_backend_schema(self):
        backend=gui._module("video_factory_ai_schema_test","ai_workflow.py")
        scoped=dict(gui.validate_brief(valid_values()),allowed_source_ids=["selected"],include_images=False,max_requests=7)
        validated=backend._validate_brief(scoped)
        self.assertEqual(validated["ta"],"上班族"); self.assertEqual(validated["allowed_source_ids"],["selected"])

    @unittest.skipUnless(os.environ.get("VIDEO_FACTORY_GUI_SMOKE")=="1","需要 macOS GUI session")
    def test_real_tk_window_constructs(self):
        app=gui.VideoFactoryApp(); app.update_idletasks()
        self.assertEqual(len(app.tabs.tabs()),5)
        self.assertIn("專案首頁",[app.tabs.tab(tab,"text") for tab in app.tabs.tabs()])
        app.destroy()


if __name__=="__main__": unittest.main()
