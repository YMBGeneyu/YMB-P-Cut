from __future__ import annotations

import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import ai_workflow
import factory
import gui
import project_store
import workflow_operator as operator
import benchmark_transcription


class SubtitleAndDedupTests(unittest.TestCase):
    def test_fourteen_char_two_line_limit_splits_into_sequential_events(self):
        with tempfile.TemporaryDirectory() as directory:
            path=Path(directory)/"subtitles.ass"
            factory._write_ass(path,[{"duration":8,"text":"甲"*60}],"立即了解","Arial")
            dialogue=[line for line in path.read_text(encoding="utf-8").splitlines() if ",Default," in line]
            self.assertEqual(len(dialogue),3)
            self.assertTrue(all(line.count(r"\N")<=1 for line in dialogue))
            chunks=factory._subtitle_chunks("A"*30)
            self.assertTrue(all(all(len(line)<=14 for line in cue.split(r"\N")) for cue in chunks))

    def test_subtitle_modes_and_independent_sizes(self):
        with tempfile.TemporaryDirectory() as directory:
            path=Path(directory)/"subtitles.ass"
            factory._write_ass(path,[{"duration":2,"text":"字幕"}],"CTA","Arial","top",42,67)
            text=path.read_text(encoding="utf-8")
            self.assertIn("Style: Default,Arial,42",text)
            self.assertIn("Style: CTA,Arial,67",text)
            factory._write_ass(path,[{"duration":2,"text":"字幕"}],"CTA","Arial","off",54,54)
            self.assertNotIn(",Default,,",path.read_text(encoding="utf-8"))

    def test_overlap_uses_source_time_and_blocks_at_seventy_percent(self):
        clips={
            "a":{"source_id":"s","start":0,"end":10},
            "b":{"source_id":"s","start":3,"end":13},
            "c":{"source_id":"s","start":4,"end":14},
            "d":{"source_id":"other","start":0,"end":10},
        }
        self.assertAlmostEqual(ai_workflow._source_time_overlap(["a"],["b"],clips),.7)
        self.assertLess(ai_workflow._source_time_overlap(["a"],["c"],clips),.7)
        self.assertEqual(ai_workflow._source_time_overlap(["a"],["d"],clips),0)


class SourceAndProjectTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory(); self.base=Path(self.temp.name)
        self.project=self.base/"project"; factory.init_product(self.project)
    def tearDown(self):self.temp.cleanup()

    def test_import_records_six_traceability_fields_and_original_name(self):
        source=self.base/"原始 公司直播.mp4"; source.write_bytes(b"video")
        operator.import_media(self.project,source)
        item=operator.load_sources(self.project)[0]
        for field in ("original_name","original_path","imported_name","size_bytes","sha256","imported_at"):
            self.assertIn(field,item)
        self.assertEqual(item["original_name"],source.name)
        self.assertEqual(item["original_path"],str(source.resolve()))

    def test_delete_transcript_and_source_move_to_project_trash(self):
        media=self.project/"media/a.mp4"; media.write_bytes(b"video")
        operator.register_media(self.project)
        item=operator.load_sources(self.project)[0]
        transcript=self.project/item["transcript_file"]; transcript.write_text("[]\n",encoding="utf-8")
        operator.delete_transcripts(self.project,[item["id"]])
        self.assertFalse(transcript.exists())
        self.assertTrue(list((self.project/".trash").glob("**/a.json")))
        transcript.write_text("[]\n",encoding="utf-8")
        operator.remove_sources(self.project,[item["id"]])
        self.assertFalse(media.exists()); self.assertEqual(operator.load_sources(self.project),[])

    def test_project_root_setting_and_delete_are_outside_app(self):
        settings=self.base/"settings"; root=self.base/"projects"
        with mock.patch.dict(os.environ,{"YMB_PCUT_SETTINGS_DIR":str(settings),"YMB_PCUT_PROJECTS_ROOT":str(root)}):
            project_store.set_projects_root(root)
            project=root/"demo"; factory.init_product(project); project_store.remember_project(project)
            destination=project_store.move_project_to_trash(project)
            self.assertFalse(project.exists()); self.assertTrue(destination.is_dir())
            self.assertEqual(destination.parent,(root/".trash").resolve())


class BriefAndTranscriptionTests(unittest.TestCase):
    def test_character_error_count_requires_reference_and_is_exact(self):
        result=benchmark_transcription.cer("益生菌ABC","益生菌ADC")
        self.assertEqual(result["edit_distance"],1)
        self.assertAlmostEqual(result["cer"],1/6,places=5)
    def test_brief_keeps_subtitle_controls_and_terms(self):
        values={"brand":"b","product_name":"p","product_id":"p","ta":"t","theme":"x","direction":"d","cta":"c",
                "target_seconds":"30","count":"5","layout":"模糊背景＋完整畫面","subtitle_mode":"上方字幕",
                "subtitle_size":"48","cta_size":"60","product_terms":"益生菌，孕期\n產品名"}
        brief=gui.validate_brief(values)
        self.assertEqual((brief["subtitle_mode"],brief["subtitle_size"],brief["cta_size"]),("top",48,60))
        self.assertEqual(brief["product_terms"],["益生菌","孕期","產品名"])

    def test_transcribe_passes_selected_model_and_product_prompt(self):
        root=Path(tempfile.mkdtemp(dir=self.base if hasattr(self,"base") else None))
        try:
            factory.init_product(root)
            media=root/"media/a.mp4"; media.write_bytes(b"video")
            operator.register_media(root)
            def run(command,**_kwargs):
                output=Path(command[command.index("--output_dir")+1])/"a.json"
                output.write_text(json.dumps({"segments":[{"words":[{"word":"益生菌。","start":0,"end":2}]}]}),encoding="utf-8")
                return mock.Mock(returncode=0,stdout="",stderr="")
            with mock.patch.object(factory,"_require_program",side_effect=lambda name:f"/fake/{name}"),mock.patch.object(factory.subprocess,"run",side_effect=run) as called:
                factory.transcribe(root,model="small",product_terms=["益生菌","產品名"])
            command=called.call_args.args[0]
            self.assertEqual(command[command.index("--model")+1],"small")
            self.assertEqual(command[command.index("--initial_prompt")+1],"益生菌、產品名")
        finally:
            import shutil; shutil.rmtree(root,ignore_errors=True)


if __name__=="__main__":unittest.main()
