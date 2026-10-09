#!/usr/bin/env python3
"""Reproducible 10-minute transcription benchmark for this Mac.

No media is uploaded. CER is reported only when a human-corrected reference
text is supplied; model-to-model disagreement is never labelled as error.
"""
from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
import time
from datetime import datetime
from pathlib import Path
from typing import Any


def normalize_text(value: str) -> str:
    return re.sub(r"[\s\W_]+", "", value.casefold(), flags=re.UNICODE)


def edit_distance(first: str, second: str) -> int:
    previous=list(range(len(second)+1))
    for row,char_a in enumerate(first,1):
        current=[row]
        for column,char_b in enumerate(second,1):
            current.append(min(current[-1]+1,previous[column]+1,previous[column-1]+(char_a!=char_b)))
        previous=current
    return previous[-1]


def cer(hypothesis: str, reference: str) -> dict[str, Any]:
    hyp,ref=normalize_text(hypothesis),normalize_text(reference)
    if not ref:raise ValueError("人工校正稿正規化後是空白")
    distance=edit_distance(ref,hyp)
    return {"edit_distance":distance,"reference_characters":len(ref),"cer":round(distance/len(ref),6)}


def _run(command: list[str]) -> tuple[float, subprocess.CompletedProcess[str]]:
    started=time.perf_counter()
    result=subprocess.run(command,capture_output=True,text=True)
    return time.perf_counter()-started,result


def benchmark(audio: Path, output: Path, reference: Path | None,
              whisper_cli: Path, mlx_cli: Path | None,
              initial_prompt: str, model_cache: Path | None = None) -> Path:
    output.mkdir(parents=True,exist_ok=True)
    reference_text=reference.read_text(encoding="utf-8") if reference else None
    report={"created_at":datetime.now().astimezone().isoformat(timespec="seconds"),
            "audio":str(audio.resolve()),"reference":str(reference.resolve()) if reference else None,"models":[]}
    configurations=[("small","openai-whisper","small"),("medium","openai-whisper","medium")]
    for label,engine,model in configurations:
        model_dir=output/label;model_dir.mkdir(exist_ok=True)
        command=[str(whisper_cli),str(audio),"--language","Chinese","--model",model,
                 "--model_dir",str(model_cache or output/"models"),"--device","cpu","--fp16","False",
                 "--word_timestamps","True","--output_format","json","--output_dir",str(model_dir)]
        if initial_prompt:command.extend(["--initial_prompt",initial_prompt])
        elapsed,result=_run(command)
        record={"label":label,"engine":engine,"model":model,"elapsed_seconds":round(elapsed,3),"returncode":result.returncode}
        produced=model_dir/f"{audio.stem}.json"
        if result.returncode==0 and produced.is_file():
            payload=json.loads(produced.read_text(encoding="utf-8"));text=str(payload.get("text",""))
            (output/f"{label}.txt").write_text(text+"\n",encoding="utf-8")
            record["characters"]=len(normalize_text(text));record["error_metrics"]=cer(text,reference_text) if reference_text else None
        else:record["error"]=(result.stderr or result.stdout)[-1500:]
        report["models"].append(record)
    if mlx_cli:
        model_dir=output/"large-v3-turbo-mlx";model_dir.mkdir(exist_ok=True)
        command=[str(mlx_cli),str(audio),"--language","zh","--model","mlx-community/whisper-large-v3-turbo",
                 "--word-timestamps","True","--output-format","json","--output-dir",str(model_dir)]
        if initial_prompt:command.extend(["--initial-prompt",initial_prompt])
        elapsed,result=_run(command)
        record={"label":"large-v3-turbo","engine":"mlx-whisper","model":"mlx-community/whisper-large-v3-turbo",
                "elapsed_seconds":round(elapsed,3),"returncode":result.returncode}
        candidates=list(model_dir.glob("*.json"))
        if result.returncode==0 and candidates:
            payload=json.loads(candidates[0].read_text(encoding="utf-8"));text=str(payload.get("text",""))
            (output/"large-v3-turbo-mlx.txt").write_text(text+"\n",encoding="utf-8")
            record["characters"]=len(normalize_text(text));record["error_metrics"]=cer(text,reference_text) if reference_text else None
        else:record["error"]=(result.stderr or result.stdout)[-1500:]
        report["models"].append(record)
    report_path=output/"benchmark-report.json"
    report_path.write_text(json.dumps(report,ensure_ascii=False,indent=2)+"\n",encoding="utf-8")
    return report_path


def main() -> int:
    parser=argparse.ArgumentParser()
    parser.add_argument("audio",type=Path)
    parser.add_argument("--output",type=Path,required=True)
    parser.add_argument("--reference",type=Path)
    parser.add_argument("--whisper-cli",type=Path,default=Path(sys.executable).parent/"whisper")
    parser.add_argument("--mlx-cli",type=Path)
    parser.add_argument("--initial-prompt",default="益生菌、孕期、私密處")
    parser.add_argument("--model-cache",type=Path,help="small/medium .pt 共用快取資料夾")
    args=parser.parse_args()
    print(benchmark(args.audio,args.output,args.reference,args.whisper_cli,args.mlx_cli,args.initial_prompt,args.model_cache))
    return 0


if __name__=="__main__":raise SystemExit(main())
