#!/usr/bin/env python3
"""Manually compare two planning models without rendering.

The command refuses real API calls unless --allow-api is supplied explicitly.
Tests inject a mock planner and therefore never use the network.
"""
from __future__ import annotations

import argparse
import csv
import json
from pathlib import Path
from typing import Any, Callable

import ai_workflow
import workflow_status


def compare(project: Path, brief: dict[str, Any], models: list[str], api_key: str,
            planner: Callable[..., Path] = ai_workflow.plan_with_ai,
            *, allow_api: bool = False, output: Path | None = None,
            rates: dict[str, tuple[float, float]] | None = None) -> Path:
    if len(models) != 2 or any(not str(model).strip() for model in models):
        raise ValueError("必須提供兩個模型")
    if planner is ai_workflow.plan_with_ai and not allow_api:
        raise ValueError("真實比較須由使用者手動加上 --allow-api；目前沒有呼叫 API")
    scoped = dict(brief, count=3)
    rows: list[dict[str, Any]] = []
    for model in models:
        draft_path = planner(project=project, brief=scoped, api_key=api_key, model=model,
                             allow_cloud=True, progress=lambda _message: None)
        draft = ai_workflow.load_draft(draft_path)
        input_tokens=sum(int(entry.get("input_tokens",0) or 0) for entry in draft.get("usage",[]) if isinstance(entry,dict))
        output_tokens=sum(int(entry.get("output_tokens",0) or 0) for entry in draft.get("usage",[]) if isinstance(entry,dict))
        model_rates=(rates or {}).get(model)
        cost=(input_tokens*model_rates[0]+output_tokens*model_rates[1])/1_000_000 if model_rates else None
        rows.append({
            "model": model,
            "scripts": len(draft.get("versions", [])),
            "relevance_reasons": " | ".join(str(item.get("reason", "")) for item in draft.get("versions", [])),
            "tokens": workflow_status.usage_tokens(draft.get("usage", [])),
            "estimated_cost_usd": round(cost,6) if cost is not None else "未提供執行當日費率",
            "draft_file": str(draft_path),
        })
    destination = output or Path(project) / "planning-model-comparison.csv"
    destination.parent.mkdir(parents=True, exist_ok=True)
    with destination.open("w", encoding="utf-8-sig", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=list(rows[0]))
        writer.writeheader();writer.writerows(rows)
    return destination


def main() -> int:
    parser = argparse.ArgumentParser(description="同一 brief 各產 3 支腳本，不渲染")
    parser.add_argument("project", type=Path);parser.add_argument("brief", type=Path)
    parser.add_argument("--model", action="append", default=[])
    parser.add_argument("--api-key", default="");parser.add_argument("--allow-api", action="store_true")
    parser.add_argument("--rates", type=Path, help="JSON：模型名稱對應 [input, output] 美元/百萬 token")
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    models = args.model or ["gpt-5.4-mini", "gpt-5.4"]
    brief = json.loads(args.brief.read_text(encoding="utf-8"))
    rates=json.loads(args.rates.read_text(encoding="utf-8")) if args.rates else None
    print(compare(args.project, brief, models, args.api_key, allow_api=args.allow_api, output=args.output,rates=rates))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
