#!/usr/bin/env python3
"""Native Windows/macOS Tk interface for the local-first video factory."""
from __future__ import annotations

import importlib.util
import json
import os
import queue
import re
import shutil
import subprocess
import sys
import threading
import time
from datetime import datetime
from pathlib import Path
from typing import Any, Callable

import tkinter as tk
from tkinter import filedialog, messagebox, simpledialog, ttk

APP_DIR = Path(__file__).resolve().parent
LAYOUTS = {"模糊背景＋完整畫面":"blur_fit", "中央裁切滿版":"center_crop"}
SUBTITLE_MODES = {"下方字幕":"bottom", "上方字幕":"top", "不燒字幕":"off"}
PRODUCT_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{0,63}")
TRANSCRIPTION_MODELS = ("small", "medium") if sys.platform == "win32" else ("small", "medium", "large-v3-turbo-mlx")
DEFAULT_TRANSCRIPTION_MODEL = "small" if sys.platform == "win32" else "large-v3-turbo-mlx"


def _module(name: str, filename: str):
    spec = importlib.util.spec_from_file_location(name, APP_DIR / filename)
    if spec is None or spec.loader is None:
        raise RuntimeError(f"無法載入 {filename}")
    result = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(result)
    return result


factory = _module("video_factory_core", "factory.py")
# ai_workflow imports the core by its historical module name. Register only
# this unambiguous alias. The workflow operator is file-loaded as well.
# Python's stdlib operator module.
sys.modules.setdefault("factory", factory)
operator = _module("video_factory_workflow_operator", "workflow_operator.py")
project_store = _module("video_factory_project_store", "project_store.py")
workflow_status = _module("video_factory_workflow_status", "workflow_status.py")
transcript_tools = _module("video_factory_transcript_tools", "transcript_tools.py")


def affected_warning_text(product: Path, ids: list[str]) -> str:
    affected = operator.affected_drafts(product, ids)
    if not affected:
        return "沒有找到會受影響的既有草稿或計畫。"
    shown = "\n".join(f"• {value}" for value in affected[:8])
    extra = f"\n…另有 {len(affected)-8} 個" if len(affected) > 8 else ""
    return f"下列 {len(affected)} 個草稿或計畫會失效：\n{shown}{extra}"


def bind_close_shortcuts(window: Any) -> None:
    close = window.destroy
    window.protocol("WM_DELETE_WINDOW", close)
    window.bind("<Escape>", lambda _event: close())
    window.bind("<Control-w>" if sys.platform == "win32" else "<Command-w>", lambda _event: close())


def clean_lines(value: str) -> list[str]:
    return [line.strip() for line in value.splitlines() if line.strip()]


def validate_brief(values: dict[str, Any]) -> dict[str, Any]:
    """Validate and normalize form data; only persistent brief fields survive."""
    required = ("brand", "product_name", "product_id", "ta", "theme", "direction", "cta")
    brief = {key: str(values.get(key, "")).strip() for key in required}
    missing = [key for key in required if not brief[key]]
    if missing:
        raise ValueError("請完整填寫品牌、產品、受眾、主題、方向與 CTA。")
    if not PRODUCT_ID.fullmatch(brief["product_id"]):
        raise ValueError("產品代號須為 1–64 個英數、底線或連字號，並以英數開頭。")
    try:
        seconds, count = int(values["target_seconds"]), int(values["count"])
    except (KeyError, TypeError, ValueError) as exc:
        raise ValueError("秒數與數量須為整數。") from exc
    if not 8 <= seconds <= 180:
        raise ValueError("秒數須介於 8 到 180。")
    if not 1 <= count <= 300:
        raise ValueError("數量須介於 1 到 300。")
    layout=LAYOUTS.get(str(values.get("layout","blur_fit")),str(values.get("layout","blur_fit")))
    if layout not in LAYOUTS.values(): raise ValueError("請選擇有效構圖方式。")
    subtitle_mode=SUBTITLE_MODES.get(str(values.get("subtitle_mode","bottom")),str(values.get("subtitle_mode","bottom")))
    if subtitle_mode not in SUBTITLE_MODES.values(): raise ValueError("請選擇有效字幕模式。")
    try:
        subtitle_size,cta_size=int(values.get("subtitle_size",54)),int(values.get("cta_size",54))
        hook_card_size=int(values.get("hook_card_size",72))
    except (TypeError,ValueError) as exc: raise ValueError("字幕與 CTA 大小須為整數。") from exc
    if not all(20<=value<=120 for value in (subtitle_size,cta_size,hook_card_size)): raise ValueError("字幕、CTA 與開頭大字卡大小須介於 20 到 120。")
    brief.update({
        "layout": layout,
        "subtitle_mode": subtitle_mode,
        "subtitle_size": subtitle_size,
        "cta_size": cta_size,
        "hook_card_size": hook_card_size,
        "target_seconds": seconds,
        "count": count,
        "approved_claims": clean_lines(str(values.get("approved_claims", ""))),
        "forbidden_claims": clean_lines(str(values.get("forbidden_claims", ""))),
        "music_file": str(values.get("music_file", "")).strip() or None,
        "product_terms": workflow_status.split_product_terms(values.get("product_terms", "")),
        "include_ranges": workflow_status.parse_time_ranges(values.get("include_ranges", "")),
        "exclude_ranges": workflow_status.parse_time_ranges(values.get("exclude_ranges", "")),
    })
    return brief


def selected_source_ids(tree: ttk.Treeview) -> list[str]:
    return [str(tree.set(item, "source_id")) for item in tree.selection() if tree.set(item, "source_id")]


def cloud_scope_text(source_ids: list[str], include_images: bool) -> str:
    image_note = "並含這些來源的抽樣畫面" if include_images else "不含任何畫面"
    return f"本次將傳送 {len(source_ids)} 個所選來源的逐字稿、核准產品文字，{image_note}。\n來源：" + \
        ("、".join(source_ids) if source_ids else "（未選取）")


def draft_versions(document: dict[str, Any]) -> list[dict[str, Any]]:
    values = document.get("versions", document.get("videos", []))
    return [item for item in values if isinstance(item, dict)] if isinstance(values, list) else []


def path_is_inside(path: Path, root: Path) -> bool:
    try: Path(path).resolve().relative_to(Path(root).resolve()); return True
    except ValueError: return False


def validated_plan_relative(product: Path, plan_path: Path) -> str:
    product=Path(product).resolve(); plan_path=Path(plan_path).resolve(); plans=(product/"plans").resolve()
    if plan_path.name!="plan.json" or not path_is_inside(plan_path,plans):
        raise ValueError("請選擇目前產品 plans 資料夾內的 plan.json。")
    document=operator.read_json(plan_path)
    if not isinstance(document,dict) or not isinstance(document.get("versions"),list) or not document["versions"]:
        raise ValueError("計畫格式錯誤或沒有可輸出的版本。")
    if not isinstance(document.get("settings"),dict): raise ValueError("計畫缺少有效的 settings。")
    if any(not isinstance(version,dict) or not isinstance(version.get("sequence"),list) or not version["sequence"] for version in document["versions"]):
        raise ValueError("計畫包含無效或空白的版本。")
    return plan_path.relative_to(product).as_posix()


def product_validation_error(product: Path) -> str | None:
    product=Path(product)
    if not product.is_dir(): return "產品資料夾不存在"
    if not (product/"config.json").is_file() or not (product/"sources.json").is_file():
        return "缺少 config.json 或 sources.json"
    try:
        factory._load_config(product.resolve()); operator.load_sources(product.resolve())
    except Exception as exc: return str(exc)
    return None


def initialize_fresh_default(default: Path, initializer: Callable[[Path],None]=factory.init_product) -> bool:
    """Initialize only a new/default tree containing no user files."""
    default=Path(default)
    if product_validation_error(default) is None:return False
    if default.exists():
        files=[path for path in default.rglob("*") if path.is_file() or path.is_symlink()]
        if files:return False
        for directory in sorted((path for path in default.rglob("*") if path.is_dir()),key=lambda p:len(p.parts),reverse=True):
            directory.rmdir()
        default.rmdir()
    initializer(default)
    return True


def valid_products(products_dir: Path) -> tuple[list[Path],list[tuple[Path,str]]]:
    products_dir=Path(products_dir); products_dir.mkdir(parents=True,exist_ok=True)
    valid,broken=[],[]
    for path in sorted((item for item in products_dir.iterdir() if item.is_dir() and not item.name.startswith(".")),key=lambda p:p.name.casefold()):
        error=product_validation_error(path)
        if error:
            broken.append((path,error))
        else:
            valid.append(path)
    return valid,broken


def call_ai_backend(backend: Any, *, product: Path, brief: dict[str, Any], api_key: str,
                    model: str, allow_cloud: bool, source_ids: list[str],
                    include_images: bool, max_requests: int, progress: Callable,
                    cancel_event: threading.Event | None = None) -> Path:
    """Single guarded gateway to cloud planning, kept small for mock testing."""
    if not allow_cloud:
        raise ValueError("尚未同意本次送出範圍；不會呼叫 API。")
    if not source_ids:
        raise ValueError("本次沒有選取可送出的素材。")
    scoped = dict(brief, allowed_source_ids=list(source_ids),
                  include_images=bool(include_images), max_requests=int(max_requests))
    return Path(backend.plan_with_ai(product=product, brief=scoped, api_key=api_key,
                                     model=model, allow_cloud=True, progress=progress,
                                     cancel_event=cancel_event))


class VideoFactoryApp(tk.Tk):
    def __init__(self) -> None:
        super().__init__()
        self.title("公司短影音工廠")
        self.geometry("1120x760")
        self.minsize(900, 640)
        self.protocol("WM_DELETE_WINDOW", self._close)
        self.ui_queue: queue.Queue[Callable[[], None]] = queue.Queue()
        self.worker: threading.Thread | None = None
        self.cancel_event = threading.Event()
        self.closing_requested = False
        self.products_dir = project_store.projects_root()
        self.product = self.products_dir / "first-project"
        self.draft_path: Path | None = None
        self.draft: dict[str, Any] = {}
        self.api_key = ""
        self.status = tk.StringVar(value="準備完成（尚未設定 API 金鑰）")
        self.progress_text = tk.StringVar(value="")
        self.elapsed_text = tk.StringVar(value="")
        self.work_started_at: float | None = None
        self.render_started_at: float | None = None
        self.output_rows: dict[str, dict[str, Any]] = {}
        self._make_ui()
        self.after(80, self._drain_queue)
        self._load_products()

    def _make_ui(self) -> None:
        style=ttk.Style(self)
        style.configure("Primary.TButton",font=("TkDefaultFont",13,"bold"),padding=(12,7))
        top = ttk.Frame(self, padding=10); top.pack(fill="x")
        ttk.Label(top, text="專案").pack(side="left")
        self.product_combo = ttk.Combobox(top, state="readonly", width=45)
        self.product_combo.pack(side="left", padx=8)
        self.product_combo.bind("<<ComboboxSelected>>", lambda _e: self._select_product())
        ttk.Button(top, text="新增專案", command=self._new_product).pack(side="left")
        ttk.Button(top, text="開啟專案…", command=self._open_project).pack(side="left",padx=4)
        ttk.Button(top, text="刪除專案", command=self._delete_project).pack(side="left")
        ttk.Button(top, text="儲存位置…", command=self._choose_projects_root).pack(side="left",padx=4)
        ttk.Button(top, text="環境檢查", command=self._doctor).pack(side="right")
        self.workflow_text=tk.StringVar(value="")
        self.workflow_frame=ttk.Frame(self,padding=(10,2));self.workflow_frame.pack(fill="x")
        self.workflow_buttons=[]
        workflow=("建立專案","匯入","轉錄","填需求","選素材","AI 規劃","核准輸出")
        for index,label in enumerate(workflow):
            if index:ttk.Label(self.workflow_frame,text="→").pack(side="left",padx=2)
            button=ttk.Button(self.workflow_frame,text=label,command=lambda i=index:self._go_workflow_step(i))
            button.pack(side="left",expand=True);self.workflow_buttons.append(button)
        self.missing_text=tk.StringVar(value="")
        ttk.Label(self,textvariable=self.missing_text,anchor="w",padding=(10,2),foreground="#9a5b00").pack(fill="x")
        bottom=ttk.Frame(self,padding=(10,5));bottom.pack(fill="x",side="bottom")
        ttk.Label(bottom,textvariable=self.status,anchor="w").pack(side="left",fill="x",expand=True)
        ttk.Label(bottom,textvariable=self.progress_text).pack(side="left",padx=8)
        self.progress_bar=ttk.Progressbar(bottom,length=180,mode="determinate",maximum=100);self.progress_bar.pack(side="left",padx=5)
        ttk.Label(bottom,textvariable=self.elapsed_text,width=12).pack(side="left")
        self.tabs = ttk.Notebook(self); self.tabs.pack(fill="both", expand=True, padx=10, pady=4)
        self.home_tab = ttk.Frame(self.tabs,padding=10)
        self.media_tab = ttk.Frame(self.tabs, padding=10)
        self.brief_tab = ttk.Frame(self.tabs, padding=10)
        self.ai_tab = ttk.Frame(self.tabs, padding=10)
        self.output_tab = ttk.Frame(self.tabs, padding=10)
        for frame, label in ((self.home_tab,"專案首頁"),(self.media_tab,"素材"),(self.brief_tab,"需求與產品"),(self.ai_tab,"AI 設定"),(self.output_tab,"腳本與成片")):
            self.tabs.add(frame, text=label)
        self._home_ui(); self._media_ui(); self._brief_ui(); self._ai_ui(); self._output_ui()

    def _guide(self,parent: ttk.Frame,key: str) -> None:
        variable=tk.StringVar(value="")
        setattr(self,f"{key}_guide",variable)
        ttk.Label(parent,textvariable=variable,foreground="#0b5d1e",font=("TkDefaultFont",13,"bold"),wraplength=1000).pack(fill="x",pady=(0,8))

    def _home_ui(self) -> None:
        self._guide(self.home_tab,"home")
        ttk.Label(self.home_tab,text="所有專案",font=("TkDefaultFont",13,"bold")).pack(anchor="w")
        self.projects_tree=ttk.Treeview(self.home_tab,columns=("name","product","created","step","outputs"),show="headings",height=7)
        for col,label,width in (("name","專案名稱",220),("product","產品",220),("created","建立日期",170),("step","目前步驟",150),("outputs","成品數",80)):
            self.projects_tree.heading(col,text=label);self.projects_tree.column(col,width=width,anchor="w")
        self.projects_tree.pack(fill="x",pady=(4,10));self.projects_tree.bind("<<TreeviewSelect>>",lambda _event:self._home_project_selected());self.projects_tree.bind("<Double-1>",lambda _event:self._open_home_project())
        project_actions=ttk.Frame(self.home_tab);project_actions.pack(fill="x",pady=(0,10))
        ttk.Button(project_actions,text="開啟選取專案",command=self._open_home_project,style="Primary.TButton").pack(side="left")
        ttk.Button(project_actions,text="新增專案精靈",command=self._new_product).pack(side="left",padx=8)
        ttk.Label(self.home_tab,text="目前專案成品",font=("TkDefaultFont",13,"bold")).pack(anchor="w")
        self.home_outputs=ttk.Treeview(self.home_tab,columns=("video","created","status","review"),show="headings",height=8)
        for col,label,width in (("video","影片",430),("created","完成時間",190),("status","輸出",100),("review","審核",100)):
            self.home_outputs.heading(col,text=label);self.home_outputs.column(col,width=width,anchor="w")
        self.home_outputs.pack(fill="both",expand=True,pady=4)
        actions=ttk.Frame(self.home_tab);actions.pack(fill="x")
        ttk.Button(actions,text="播放",command=self._play_output,style="Primary.TButton").pack(side="left")
        ttk.Button(actions,text="標記通過",command=lambda:self._review_output("approved")).pack(side="left",padx=6)
        ttk.Button(actions,text="標記停用",command=lambda:self._review_output("disabled")).pack(side="left")
        ttk.Button(actions,text="開啟成品資料夾",command=self._open_output_folder).pack(side="right")

    def _media_ui(self) -> None:
        self._guide(self.media_tab,"media")
        options=ttk.Frame(self.media_tab);options.pack(fill="x",pady=(0,8))
        ttk.Label(options,text="轉錄模型").pack(side="left")
        self.transcription_model=tk.StringVar(value=DEFAULT_TRANSCRIPTION_MODEL)
        ttk.Combobox(options,textvariable=self.transcription_model,values=TRANSCRIPTION_MODELS,state="readonly",width=24).pack(side="left",padx=6)
        ttk.Button(options,text="管理詞彙表…",command=self._manage_glossary).pack(side="left",padx=8)
        ttk.Label(options,text="首次使用模型會先提示下載；公司影片不會因此上傳。",foreground="#555555").pack(side="left")
        buttons = ttk.Frame(self.media_tab); buttons.pack(fill="x", pady=(0, 8))
        self.import_file_button=ttk.Button(buttons, text="匯入影片…", command=self._import_files,style="Primary.TButton"); self.import_file_button.pack(side="left")
        self.import_folder_button=ttk.Button(buttons, text="匯入資料夾…", command=self._import_folder); self.import_folder_button.pack(side="left", padx=6)
        self.transcribe_button=ttk.Button(buttons, text="本機轉錄", command=self._transcribe,style="Primary.TButton"); self.transcribe_button.pack(side="left")
        self.transcribe_reason=tk.StringVar(value="");ttk.Label(buttons,textvariable=self.transcribe_reason,foreground="#9a5b00").pack(side="left",padx=6)
        ttk.Button(buttons, text="重新轉錄選取來源", command=self._retranscribe).pack(side="left",padx=4)
        ttk.Button(buttons, text="重新轉錄全部", command=self._retranscribe_all).pack(side="left",padx=4)
        ttk.Button(buttons,text="刪除選取逐字稿",command=self._delete_transcript).pack(side="left",padx=4)
        ttk.Button(buttons,text="移除選取素材",command=self._remove_source).pack(side="left",padx=4)
        ttk.Button(buttons, text="修正字幕…", command=self._edit_transcript).pack(side="left",padx=6)
        ttk.Button(buttons,text="編輯標籤…",command=self._edit_tags).pack(side="left")
        ttk.Label(self.media_tab, text="在表格中多選，作為本次可送 AI 的範圍").pack(anchor="w",pady=(0,6))
        self.sources = ttk.Treeview(self.media_tab, columns=("source_id","file","tags","state"), show="headings", selectmode="extended")
        for col, label, width in (("source_id","來源 ID",150),("file","原始檔名",430),("tags","標籤",220),("state","逐字稿",120)):
            self.sources.heading(col,text=label); self.sources.column(col,width=width,anchor="w")
        self.sources.pack(fill="both", expand=True)
        self.sources.bind("<<TreeviewSelect>>",lambda _event:self._update_workflow_state())

    def _brief_ui(self) -> None:
        self._guide(self.brief_tab,"brief")
        self.brief_vars: dict[str, tk.StringVar] = {}
        brief_actions=ttk.Frame(self.brief_tab);brief_actions.pack(fill="x",pady=(0,6))
        self.save_brief_button=ttk.Button(brief_actions,text="儲存需求",command=self._save_brief,style="Primary.TButton"); self.save_brief_button.pack(side="right")
        self.brief_reason=tk.StringVar(value="");ttk.Label(brief_actions,textvariable=self.brief_reason,foreground="#9a5b00").pack(side="right",padx=8)
        form = ttk.Frame(self.brief_tab); form.pack(fill="x")
        fields = (("brand","品牌 *","例：陽明生醫"),("product_name","產品名稱 *","例：一家人益生菌"),("product_id","產品代號 *","例：probiotic-01"),("product_terms","產品詞彙","例：益生菌、孕期、私密處"),("ta","目標受眾（TA）*","例：30–45 歲久坐上班族"),("theme","主題 *","例：飯後容易脹氣"),("direction","內容方向 *","例：先說痛點，再用直播解說回答"),("cta","CTA *","例：立即了解更多"),("include_ranges","只用這些時段","例：422 42:40–49:11（可多段）"),("exclude_ranges","排除這些時段","例：422 00:00–05:00"),("target_seconds","秒數 *","例：30（範圍 8–180）"),("count","數量 *","例：10（範圍 1–300）"),("music_file","配樂（選填）","選擇具廣告使用權的音樂"))
        for row,(key,label,example) in enumerate(fields):
            ttk.Label(form,text=label).grid(row=row,column=0,sticky="w",pady=3)
            var=tk.StringVar(); self.brief_vars[key]=var
            ttk.Entry(form,textvariable=var,width=72).grid(row=row,column=1,sticky="ew",padx=8,pady=3)
            if key=="music_file": ttk.Button(form,text="選擇配樂…",command=self._choose_music).grid(row=row,column=2,sticky="w")
            else:ttk.Label(form,text=example,foreground="#777777").grid(row=row,column=2,sticky="w")
        self.brief_vars["target_seconds"].set("30"); self.brief_vars["count"].set("10")
        ttk.Label(form,text="直式構圖").grid(row=len(fields),column=0,sticky="w")
        self.brief_vars["layout"]=tk.StringVar(value=next(iter(LAYOUTS)))
        ttk.Combobox(form,textvariable=self.brief_vars["layout"],values=list(LAYOUTS),state="readonly").grid(row=len(fields),column=1,sticky="ew",padx=8)
        ttk.Label(form,text="中央裁切可能裁掉側邊人物／產品；請先預覽。不是講者追蹤。",wraplength=600).grid(row=len(fields)+1,column=1,sticky="w")
        ttk.Label(form,text="字幕模式").grid(row=len(fields)+2,column=0,sticky="w",pady=3)
        self.brief_vars["subtitle_mode"]=tk.StringVar(value="下方字幕")
        ttk.Combobox(form,textvariable=self.brief_vars["subtitle_mode"],values=list(SUBTITLE_MODES),state="readonly").grid(row=len(fields)+2,column=1,sticky="ew",padx=8)
        size_row=ttk.Frame(form); size_row.grid(row=len(fields)+3,column=1,sticky="w",padx=8,pady=3)
        self.brief_vars["subtitle_size"]=tk.StringVar(value="54"); self.brief_vars["cta_size"]=tk.StringVar(value="54"); self.brief_vars["hook_card_size"]=tk.StringVar(value="72")
        ttk.Label(form,text="字體大小").grid(row=len(fields)+3,column=0,sticky="w")
        ttk.Label(size_row,text="字幕").pack(side="left"); ttk.Spinbox(size_row,from_=20,to=120,textvariable=self.brief_vars["subtitle_size"],width=6).pack(side="left",padx=(4,12))
        ttk.Label(size_row,text="CTA").pack(side="left"); ttk.Spinbox(size_row,from_=20,to=120,textvariable=self.brief_vars["cta_size"],width=6).pack(side="left",padx=4)
        ttk.Label(size_row,text="開頭大字卡").pack(side="left",padx=(12,0)); ttk.Spinbox(size_row,from_=20,to=120,textvariable=self.brief_vars["hook_card_size"],width=6).pack(side="left",padx=4)
        form.columnconfigure(1,weight=1)
        text_frame=ttk.Frame(self.brief_tab); text_frame.pack(fill="both",expand=True,pady=8)
        ttk.Label(text_frame,text="核准說法（每行一項）").grid(row=0,column=0,sticky="w")
        ttk.Label(text_frame,text="禁用說法（每行一項）").grid(row=0,column=1,sticky="w")
        self.approved_text=tk.Text(text_frame,height=7,width=36,wrap="word"); self.forbidden_text=tk.Text(text_frame,height=7,width=36,wrap="word")
        self.approved_text.grid(row=1,column=0,sticky="nsew",padx=(0,4)); self.forbidden_text.grid(row=1,column=1,sticky="nsew",padx=(4,0))
        text_frame.columnconfigure(0,weight=1); text_frame.columnconfigure(1,weight=1); text_frame.rowconfigure(1,weight=1)

    def _ai_ui(self) -> None:
        self._guide(self.ai_tab,"ai")
        grid=ttk.Frame(self.ai_tab); grid.pack(fill="x")
        ttk.Label(grid,text="OpenAI API 金鑰").grid(row=0,column=0,sticky="w",pady=5)
        self.key_var=tk.StringVar(); ttk.Entry(grid,textvariable=self.key_var,show="•",width=55).grid(row=0,column=1,sticky="ew",padx=8)
        vault_name="Windows 認證管理員" if sys.platform=="win32" else "macOS 鑰匙圈"
        self.remember_var=tk.BooleanVar(value=False); ttk.Checkbutton(grid,text=f"記住到 {vault_name}",variable=self.remember_var).grid(row=0,column=2,sticky="w")
        ttk.Button(grid,text="刪除已記住金鑰",command=self._forget_key).grid(row=0,column=3,sticky="w",padx=5)
        ttk.Label(grid,text="模型").grid(row=1,column=0,sticky="w",pady=5)
        self.model_var=tk.StringVar(value="gpt-5.4-mini"); ttk.Entry(grid,textvariable=self.model_var).grid(row=1,column=1,sticky="ew",padx=8)
        ttk.Label(grid,text="最大請求數").grid(row=2,column=0,sticky="w",pady=5)
        self.max_requests=tk.IntVar(value=20); ttk.Spinbox(grid,from_=1,to=200,textvariable=self.max_requests,width=8).grid(row=2,column=1,sticky="w",padx=8)
        grid.columnconfigure(1,weight=1)
        self.allow_cloud=tk.BooleanVar(value=False)
        ttk.Checkbutton(self.ai_tab,text="允許本次所選逐字稿與核准產品文字送至 OpenAI",variable=self.allow_cloud).pack(anchor="w",pady=(18,4))
        self.include_images=tk.BooleanVar(value=False)
        ttk.Checkbutton(self.ai_tab,text="同時允許所選來源的必要抽樣畫面（不傳完整原片）",variable=self.include_images).pack(anchor="w")
        ttk.Label(self.ai_tab,text="每次只包含『素材』頁目前選取的來源。逐字稿與畫面可能含敏感內容，送出前會再次顯示範圍。",wraplength=850).pack(anchor="w",pady=8)
        actions=ttk.Frame(self.ai_tab); actions.pack(fill="x",pady=12)
        self.plan_button=ttk.Button(actions,text="AI 規劃…",command=self._plan,style="Primary.TButton"); self.plan_button.pack(side="left")
        self.plan_reason=tk.StringVar(value="");ttk.Label(actions,textvariable=self.plan_reason,foreground="#9a5b00").pack(side="left",padx=6)
        ttk.Button(actions,text="取消目前工作",command=self._cancel).pack(side="left",padx=8)
        self.api_state=ttk.Label(actions,text="API 未設定",foreground="#b00020"); self.api_state.pack(side="left",padx=15)
        self.key_var.trace_add("write",lambda *_: self.api_state.configure(text="API 已設定（未送出）" if self.key_var.get().strip() else "API 未設定",foreground="#207020" if self.key_var.get().strip() else "#b00020"))

    def _output_ui(self) -> None:
        self._guide(self.output_tab,"output")
        actions=ttk.Frame(self.output_tab); actions.pack(fill="x",pady=(0,8))
        ttk.Button(actions,text="查看細節",command=self._details).pack(side="left")
        ttk.Button(actions,text="開啟原片",command=self._open_source).pack(side="left",padx=6)
        ttk.Button(actions,text="構圖預覽",command=self._preview_layout).pack(side="left",padx=4)
        self.render_button=ttk.Button(actions,text="核准選中並渲染",command=self._approve_render,style="Primary.TButton"); self.render_button.pack(side="left")
        self.render_reason=tk.StringVar(value="");ttk.Label(actions,textvariable=self.render_reason,foreground="#9a5b00").pack(side="left",padx=6)
        actions=ttk.Frame(self.output_tab); actions.pack(fill="x",pady=(0,8))
        ttk.Button(actions,text="重新開啟草稿…",command=self._open_draft).pack(side="left",padx=6)
        ttk.Button(actions,text="重新輸出已核准計畫…",command=self._rerender_plan).pack(side="left")
        ttk.Button(actions,text="將已用時段加入排除",command=self._exclude_used_ranges).pack(side="left",padx=6)
        ttk.Button(actions,text="開啟成品資料夾",command=lambda:self._open_path(operator.latest_render_directory(self.product))).pack(side="right")
        cols=("video_id","status","core_theme","hypothesis","hook","opening_card","source_ranges","coherence","warnings","seconds")
        self.versions=ttk.Treeview(self.output_tab,columns=cols,show="headings",selectmode="extended")
        for col,label,width in (("video_id","影片 ID",100),("status","結果",80),("core_theme","核心主題",120),("hypothesis","測試假設",190),("hook","Hook",220),("opening_card","開頭大字卡",140),("source_ranges","來源時段",180),("coherence","連貫度",75),("warnings","提醒",170),("seconds","秒數",55)):
            self.versions.heading(col,text=label); self.versions.column(col,width=width,anchor="w")
        self.versions.pack(fill="both",expand=True)
        ttk.Button(self.output_tab,text="修改選取版本的大字卡…",command=self._edit_opening_card).pack(anchor="w",pady=4)
        ttk.Label(self.output_tab,text="可選模糊背景或中央裁切；構圖預覽僅顯示開頭片段，不含字幕。成片保留原聲，可選配樂並加入字幕；目前統一輸出 1080×1920 MP4。本版本不提供 AI 配音。",wraplength=950).pack(anchor="w",pady=(8,0))

    def _go_workflow_step(self,index: int) -> None:
        target={0:self.home_tab,1:self.media_tab,2:self.media_tab,3:self.brief_tab,4:self.media_tab,5:self.ai_tab,6:self.output_tab}.get(index,self.home_tab)
        self.tabs.select(target)

    def _refresh_home(self) -> None:
        if not hasattr(self,"projects_tree"):return
        self.projects_tree.delete(*self.projects_tree.get_children())
        paths=[]
        if self.products_dir.is_dir():paths.extend(path for path in self.products_dir.iterdir() if path.is_dir() and not path.name.startswith("."))
        for path in project_store.recent_projects():
            if path not in paths:paths.append(path)
        for path in sorted(paths,key=lambda item:item.name.casefold()):
            if product_validation_error(path) is not None:continue
            summary=workflow_status.project_summary(path)
            created=str(summary["created_at"])[:10]
            self.projects_tree.insert("","end",iid=str(path),values=(summary["name"],summary["product"],created,summary["step"],summary["output_count"]))
        self._refresh_home_outputs(self.product)

    def _refresh_home_outputs(self,project: Path) -> None:
        self.home_outputs.delete(*self.home_outputs.get_children());self.output_rows={}
        labels={"pending":"待審核","approved":"通過","disabled":"停用"}
        for number,item in enumerate(workflow_status.rendered_outputs(project)):
            iid=f"output-{number}";self.output_rows[iid]=item
            self.home_outputs.insert("","end",iid=iid,values=(item["video_id"],item["created_at"][:19].replace("T"," "),item["status"],labels.get(item["review_status"],item["review_status"])))

    def _home_project_selected(self) -> None:
        selected=self.projects_tree.selection()
        if len(selected)==1:self._refresh_home_outputs(Path(selected[0]))

    def _open_home_project(self) -> None:
        selected=self.projects_tree.selection()
        if len(selected)!=1:messagebox.showinfo("選擇專案","請先在專案首頁選取一個專案。",parent=self);return
        path=Path(selected[0]).resolve();project_store.remember_project(path);self.product=path;self._load_products();self.tabs.select(self.media_tab)

    def _selected_output(self) -> dict[str,Any]|None:
        selected=self.home_outputs.selection()
        return self.output_rows.get(selected[0]) if len(selected)==1 else None

    def _play_output(self) -> None:
        item=self._selected_output()
        if not item:messagebox.showinfo("選擇成品","請先選取一支成品。",parent=self);return
        path=item.get("output_path")
        if not isinstance(path,Path) or not path.is_file():messagebox.showerror("找不到成品","成品檔案不存在。",parent=self);return
        self._open_path(path)

    def _review_output(self,status: str) -> None:
        item=self._selected_output()
        if not item:messagebox.showinfo("選擇成品","請先選取一支成品。",parent=self);return
        try:workflow_status.set_review_status(item["manifest_path"],int(item["record_index"]),status)
        except Exception as exc:messagebox.showerror("無法更新",str(exc),parent=self);return
        self._refresh_home_outputs(Path(item["manifest_path"]).parents[2])

    def _open_output_folder(self) -> None:
        item=self._selected_output()
        if item and isinstance(item.get("output_path"),Path):self._open_path(item["output_path"].parent)
        else:
            try:self._open_path(operator.latest_render_directory(self.product))
            except Exception:messagebox.showinfo("還沒有成品","這個專案尚未產生成品。",parent=self)

    def _set_progress(self,message: str,current: int|None=None,total: int|None=None,unit: str="") -> None:
        self.status.set(message)
        if current is not None and total:
            self.progress_bar.stop();self.progress_bar.configure(mode="determinate",maximum=total,value=current)
            self.progress_text.set(f"第 {current} / {total} {unit}".strip())
        else:
            self.progress_bar.configure(mode="indeterminate");self.progress_bar.start(12);self.progress_text.set(message)

    def _progress_callback(self,event: Any) -> None:
        if isinstance(event,dict):
            self._post(lambda event=event:self._set_progress(str(event.get("message","處理中…")),event.get("current"),event.get("total"),str(event.get("unit",""))))
        else:
            message=str(event);match=re.search(r"第\s*(\d+)\s*/\s*(\d+)\s*(個請求|支)?",message)
            self._post(lambda message=message,match=match:self._set_progress(message,int(match.group(1)) if match else None,int(match.group(2)) if match else None,match.group(3) if match and match.group(3) else ""))

    def _tick_elapsed(self) -> None:
        if self.work_started_at is None:return
        elapsed=max(0,int(time.monotonic()-self.work_started_at));minutes,seconds=divmod(elapsed,60)
        self.elapsed_text.set(f"經過 {minutes:02d}:{seconds:02d}")
        if self._busy():self.after(1000,self._tick_elapsed)

    def _notify(self,title: str,message: str) -> None:
        try:self.bell()
        except tk.TclError:pass
        threading.Thread(target=workflow_status.notify_system,args=(title,message),daemon=True).start()

    def _result_dialog(self,title: str,summary: str,reasons: list[str]|None=None,folder: Path|None=None) -> None:
        window=tk.Toplevel(self);window.title(title);window.geometry("640x250");window.transient(self)
        bind_close_shortcuts(window)
        ttk.Label(window,text=summary,font=("TkDefaultFont",15,"bold"),wraplength=590).pack(anchor="w",padx=18,pady=(18,10))
        preview="沒有其他原因。" if not reasons else f"共有 {len(reasons)} 項明細；按「查看原因」可閱讀完整內容。"
        ttk.Label(window,text=preview,wraplength=590).pack(anchor="w",padx=18,pady=6)
        actions=ttk.Frame(window);actions.pack(fill="x",padx=18,pady=12)
        if folder:ttk.Button(actions,text="開啟成品資料夾",command=lambda:(self._open_path(folder),window.destroy()),style="Primary.TButton").pack(side="left")
        ttk.Button(actions,text="查看原因",command=lambda:self._reason_window(title,reasons or [])).pack(side="left",padx=8)
        ttk.Button(actions,text="關閉",command=window.destroy).pack(side="right")

    def _reason_window(self,title: str,reasons: list[str]) -> None:
        detail=tk.Toplevel(self);detail.title(f"{title}：完整明細");detail.geometry("760x520");detail.transient(self)
        bind_close_shortcuts(detail)
        frame=ttk.Frame(detail,padding=12);frame.pack(fill="both",expand=True)
        scroll=ttk.Scrollbar(frame);scroll.pack(side="right",fill="y")
        text=tk.Text(frame,wrap="word",yscrollcommand=scroll.set);scroll.configure(command=text.yview)
        text.insert("1.0","\n\n".join(f"{index}. {reason}" for index,reason in enumerate(reasons,1)) or "沒有其他原因。")
        text.configure(state="disabled");text.pack(fill="both",expand=True)
        ttk.Button(detail,text="關閉",command=detail.destroy).pack(pady=(0,12))

    def _post(self, fn: Callable[[],None]) -> None: self.ui_queue.put(fn)
    def _busy(self) -> bool: return bool(self.worker and self.worker.is_alive())
    def _drain_queue(self) -> None:
        try:
            while True: self.ui_queue.get_nowait()()
        except queue.Empty: pass
        self.after(80,self._drain_queue)
    def _run(self,label: str,work: Callable[[],Any],done: Callable[[Any],None]|None=None,
             failed: Callable[[Exception],None]|None=None) -> None:
        if self._busy(): messagebox.showinfo("工作進行中","請先等待或取消目前工作。"); return
        self.cancel_event.clear();self.work_started_at=time.monotonic();self._set_progress(label);self.elapsed_text.set("經過 00:00");self.after(1000,self._tick_elapsed);self.product_combo.configure(state="disabled")
        def finish(result: Any=None, error: Exception|None=None) -> None:
            self.product_combo.configure(state="readonly")
            self.progress_bar.stop();self.progress_bar.configure(mode="determinate",value=0);self.progress_text.set("");self.work_started_at=None
            now=datetime.now().strftime("%H:%M")
            if error is not None:
                self.status.set(f"未完成：{error}，{now}");self._notify("YMB P-Cut 未完成",str(error))
                if failed:failed(error)
                else:messagebox.showerror("未完成",str(error),parent=self)
            else:
                try:
                    done(result) if done else None
                    if self.status.get()==label:self.status.set(f"完成，{now}")
                except Exception as exc:self.status.set(f"未完成：{exc}，{now}");self._notify("YMB P-Cut 未完成",str(exc));messagebox.showerror("未完成",str(exc),parent=self)
            self._update_workflow_state();self._refresh_home()
        def target():
            try:
                result=work()
                self._post(lambda: finish(result=result))
            except Exception as exc:
                self._post(lambda exc=exc: finish(error=exc))
        self.worker=threading.Thread(target=target,daemon=False); self.worker.start()

    def _load_products(self) -> None:
        self.products_dir=project_store.projects_root()
        self.products_dir.mkdir(parents=True,exist_ok=True)
        default_product=self.products_dir/"first-project"
        valid,broken=valid_products(self.products_dir)
        for recent in project_store.recent_projects():
            if recent not in valid and product_validation_error(recent) is None: valid.append(recent)
        if not valid:
            try:
                initialize_fresh_default(default_product)
            except Exception as exc:
                messagebox.showerror("無法建立預設專案",str(exc),parent=self)
            valid,broken=valid_products(self.products_dir)
        values=[str(path) for path in valid]
        self.product_combo["values"]=values
        self.product_combo.set("")
        if str(self.product) in values: self.product_combo.set(str(self.product))
        elif str(default_product) in values: self.product_combo.set(str(default_product))
        elif values: self.product_combo.set(values[0])
        if self.product_combo.get(): self._select_product()
        self._refresh_home()
        if broken:
            names="\n".join(f"{path.name}：{error}" for path,error in broken)
            messagebox.showwarning("略過殘缺專案",f"下列資料夾未加入專案選單；為避免覆蓋既有資料，未自動建立空設定：\n{names}",parent=self)
    def _select_product(self) -> None:
        if self._busy(): messagebox.showinfo("工作進行中","工作完成前不能切換產品。"); self.product_combo.set(str(self.product)); return
        self.product=Path(self.product_combo.get()).resolve(); project_store.remember_project(self.product); self.draft_path=None; self.draft={}; self.versions.delete(*self.versions.get_children())
        self.allow_cloud.set(False); self.include_images.set(False)
        try:
            configured=str(operator.read_json(self.product/"config.json").get("transcription_model",DEFAULT_TRANSCRIPTION_MODEL))
            self.transcription_model.set(configured if configured in TRANSCRIPTION_MODELS else DEFAULT_TRANSCRIPTION_MODEL)
        except Exception:self.transcription_model.set(DEFAULT_TRANSCRIPTION_MODEL)
        self._refresh_sources(); self._load_brief();self._refresh_home_outputs(self.product)
    def _new_product(self) -> None:
        name=simpledialog.askstring("新增專案 1/3","專案名稱（英數、底線或連字號）：",parent=self)
        if not name: return
        if not PRODUCT_ID.fullmatch(name): messagebox.showerror("名稱不正確","請使用英數、底線或連字號。"); return
        product_name=simpledialog.askstring("新增專案 2/3","這個專案的產品名稱：",parent=self)
        if not product_name or not product_name.strip():return
        path=self.products_dir/name
        def work():
            factory.init_product(path)
            workflow_status.write_json(path/"project.json",{"name":name,"product":product_name.strip(),"created_at":datetime.now().astimezone().isoformat(timespec="seconds")})
            config=operator.read_json(path/"config.json");config["product_id"]=name;operator.write_json(path/"config.json",config)
            return path
        def done(_path):
            self.product=path;self._load_products()
            if messagebox.askyesno("新增專案 3/3","專案已建立。現在要匯入影片嗎？",parent=self):
                values=filedialog.askopenfilenames(parent=self,title="選擇影片",filetypes=[("影片","*.mp4 *.mov *.m4v *.mkv *.webm")])
                if values:self._import_paths([Path(value) for value in values])
                else:self.tabs.select(self.media_tab)
            else:self.tabs.select(self.media_tab)
        self._run("建立專案…",work,done)
    def _open_project(self) -> None:
        if self._busy(): messagebox.showinfo("工作進行中","工作完成前不能切換專案。"); return
        value=filedialog.askdirectory(parent=self,title="選擇 YMB P-Cut 專案")
        if not value:return
        path=Path(value).resolve(); error=product_validation_error(path)
        if error: messagebox.showerror("無法開啟專案",error,parent=self); return
        project_store.remember_project(path); self.product=path; self._load_products()
    def _delete_project(self) -> None:
        if self._busy(): messagebox.showinfo("工作進行中","工作完成前不能刪除專案。"); return
        error=product_validation_error(self.product)
        if error: messagebox.showerror("無法刪除專案",error,parent=self); return
        if not messagebox.askyesno("刪除專案",f"整個專案會移到專案儲存位置內的 .trash，可由管理者復原。\n\n{self.product}",parent=self):return
        try: project_store.move_project_to_trash(self.product)
        except Exception as exc: messagebox.showerror("刪除失敗",str(exc),parent=self); return
        self.product=self.products_dir/"first-project"; self._load_products()
    def _choose_projects_root(self) -> None:
        if self._busy(): messagebox.showinfo("工作進行中","工作完成前不能變更儲存位置。"); return
        value=filedialog.askdirectory(parent=self,title="選擇專案儲存位置",initialdir=self.products_dir)
        if not value:return
        try:self.products_dir=project_store.set_projects_root(Path(value))
        except Exception as exc:messagebox.showerror("無法設定",str(exc),parent=self);return
        self.product=self.products_dir/"first-project"; self._load_products()
    def _refresh_sources(self) -> None:
        self.sources.delete(*self.sources.get_children())
        error=product_validation_error(self.product)
        if error: self.status.set(f"產品無法使用：{error}"); return
        try: values=operator.load_sources(self.product)
        except Exception as exc: self.status.set(f"來源清單錯誤：{exc}"); return
        for source in values:
            transcript=self.product/str(source.get("transcript_file",""))
            state="待分析"
            if transcript.is_file():
                try:
                    rows=operator.read_json(transcript)
                    pending=sum(1 for row in rows if isinstance(row,dict) and row.get("needs_review") is True)
                    quality=workflow_status.transcript_quality(rows)
                    state="逐字稿疑似異常" if quality["suspicious"] else f"{pending} 段需處理" if pending else "已完成"
                except Exception: state="逐字稿損壞"
            filename=source.get("original_name") or Path(str(source.get("file",""))).name
            tags="、".join(str(tag) for tag in source.get("tags",[]) if str(tag).strip())
            self.sources.insert("", "end", values=(source.get("id",""),filename,tags,state))
        self._update_workflow_state()
    def _import_files(self) -> None:
        if not self._require_product_ready():return
        values=filedialog.askopenfilenames(parent=self,title="選擇影片",filetypes=[("影片","*.mp4 *.mov *.m4v *.mkv *.webm")])
        if values: self._import_paths([Path(v) for v in values])
    def _import_folder(self) -> None:
        if not self._require_product_ready():return
        value=filedialog.askdirectory(parent=self,title="選擇影片資料夾")
        if value: self._import_paths([Path(value)])
    def _require_product_ready(self) -> bool:
        error=product_validation_error(self.product)
        if error: messagebox.showerror("產品尚未初始化",f"目前產品無法匯入素材：{error}\n請建立新產品或請維護人員修復；不會自動建立空來源清單。",parent=self); return False
        return True
    def _import_paths(self,paths: list[Path]) -> None:
        product=self.product
        def work(): return [operator.import_media(product,p) for p in paths]
        self._run("正在匯入影片…",work,lambda _r:self._refresh_sources())
    def _transcribe(self) -> None:
        product=self.product
        brief_vars=getattr(self,"brief_vars",{})
        term_var=brief_vars.get("product_terms")
        terms=workflow_status.split_product_terms(term_var.get() if term_var else "")
        model=VideoFactoryApp._prepare_transcription_model(self) if hasattr(self,"transcription_model") else None
        if model is False:return
        self._run("本機轉錄中（資料不會上傳）…",lambda:factory.transcribe(product,model=model,product_terms=terms,progress=self._progress_callback),self._transcribe_done)
    def _transcribe_done(self, report) -> None:
        self._refresh_sources()
        if not isinstance(report,dict): return
        failed=report.get("failed",[])
        pending=sum(item.get("count",0) for item in report.get("needs_review",[]))
        retranscribed=sum(int(item.get("count",0)) for item in report.get("retranscribed_segments",[]))
        text=f"轉錄完成 {len(report.get('completed',[]))} 支；略過 {len(report.get('skipped',[]))} 支；失敗 {len(failed)} 支；幻聽自動重轉 {retranscribed} 段；{pending} 段需人工處理。\n標示需人工處理的片段不會提供給 AI。"
        reasons=[f"{item.get('source_id')}: {item.get('error')}" for item in failed]
        if reasons:text+="\n"+"\n".join(reasons)
        title="轉錄部分完成" if failed else "轉錄完成"
        self.status.set(f"{title}：{len(report.get('completed',[]))} 支，{datetime.now().strftime('%H:%M')}")
        self._notify(f"YMB P-Cut {title}",text.split("\n",1)[0]);self._result_dialog(title,text,reasons=reasons)

    def _retranscribe(self) -> None:
        if self._busy():
            messagebox.showinfo("工作進行中", "請先等待目前工作完成。")
            return
        ids=selected_source_ids(self.sources)
        if not ids:
            messagebox.showinfo("未選取", "請選擇要重新轉錄的來源。")
            return
        if not messagebox.askokcancel("重新轉錄", "將依句末或至少 0.4 秒停頓重新切成 3–15 秒片段。成功後先備份舊逐字稿，再替換為未核准的新逐字稿；相關舊草稿可能失效，需要重新規劃。原片不會修改。",parent=self):
            return
        model=VideoFactoryApp._prepare_transcription_model(self) if hasattr(self,"transcription_model") else None
        if model is False:return
        product=self.product
        brief_vars=getattr(self,"brief_vars",{})
        term_var=brief_vars.get("product_terms")
        terms=workflow_status.split_product_terms(term_var.get() if term_var else "")
        def work():
            kwargs={"source_ids":ids,"force":True}
            if model:kwargs["model"]=model
            if terms:kwargs["product_terms"]=terms
            if hasattr(self,"_progress_callback"):kwargs["progress"]=self._progress_callback
            return factory.transcribe(product,**kwargs)
        self._run("重新轉錄選取來源…",work,self._transcribe_done)

    def _prepare_transcription_model(self) -> str|None|bool:
        model=self.transcription_model.get().strip()
        if factory.transcription_model_download_required(model):
            message=(f"首次使用 {model} 需要從網路下載模型，可能約數百 MB 到數 GB，耗時依網路而定。\n\n"
                     "只會下載模型；公司影片和逐字稿不會上傳。是否繼續？")
            if not messagebox.askokcancel("需要下載轉錄模型",message,parent=self):return False
        try:
            config=operator.read_json(self.product/"config.json");config["transcription_model"]=model;operator.write_json(self.product/"config.json",config)
        except Exception as exc:
            messagebox.showerror("無法儲存模型設定",str(exc),parent=self);return False
        return model

    def _retranscribe_all(self) -> None:
        ids=[str(self.sources.set(item,"source_id")) for item in self.sources.get_children()]
        if not ids:messagebox.showinfo("沒有素材","請先匯入影片。");return
        self.sources.selection_set(self.sources.get_children())
        self._retranscribe()

    def _manage_glossary(self) -> None:
        glossary=transcript_tools.load_glossary(self.product)
        window=tk.Toplevel(self);window.title("專案詞彙表：錯字 → 正確");window.geometry("620x460");window.transient(self)
        tree=ttk.Treeview(window,columns=("wrong","correct"),show="headings");tree.heading("wrong",text="錯字");tree.heading("correct",text="正確文字");tree.pack(fill="both",expand=True,padx=12,pady=12)
        for wrong,correct in glossary.items():tree.insert("","end",values=(wrong,correct))
        actions=ttk.Frame(window);actions.pack(fill="x",padx=12,pady=(0,12))
        def add():
            wrong=simpledialog.askstring("新增詞條","錯字：",parent=window)
            if not wrong:return
            correct=simpledialog.askstring("新增詞條","正確文字：",parent=window)
            if correct:
                try:transcript_tools.validate_entry(wrong,correct,values())
                except ValueError as exc:messagebox.showerror("無法新增詞條",str(exc),parent=window);return
                tree.insert("","end",values=(wrong.strip(),correct.strip()))
        def delete():
            for item in tree.selection():tree.delete(item)
        def values():return {str(tree.set(item,"wrong")).strip():str(tree.set(item,"correct")).strip() for item in tree.get_children()}
        def save(apply=False):
            if apply:
                ids=[str(item.get("id")) for item in operator.load_sources(self.product) if item.get("id")]
                warning=affected_warning_text(self.product,ids)
                if not messagebox.askyesno("套用詞彙表",warning+"\n\n套用後逐字稿文字會改變，相關草稿與計畫需重新產生。是否繼續？",parent=window):return
            try:
                transcript_tools.save_glossary(self.product,values())
                result=transcript_tools.apply_to_project(self.product) if apply else None
            except Exception as exc:messagebox.showerror("詞彙表失敗",str(exc),parent=window);return
            if result:
                details="\n".join(f"• {wrong} → {values().get(wrong,'')}：{count} 處" for wrong,count in result.get("by_term",{}).items()) or "沒有找到可替換內容。"
                messagebox.showinfo("已套用",f"修改 {result['replacements']} 處，影響 {result['files_changed']} 份逐字稿；原檔已備份。\n\n{details}",parent=window);self._refresh_sources()
            else:messagebox.showinfo("已儲存","詞彙表已儲存；之後的新轉錄會自動套用。",parent=window)
        ttk.Button(actions,text="新增",command=add).pack(side="left");ttk.Button(actions,text="刪除選取",command=delete).pack(side="left",padx=6)
        ttk.Button(actions,text="套用到全部逐字稿",command=lambda:save(True),style="Primary.TButton").pack(side="right")
        ttk.Button(actions,text="只儲存",command=lambda:save(False)).pack(side="right",padx=6)

    def _affected_warning(self, ids: list[str]) -> str:
        return affected_warning_text(self.product,ids)

    def _delete_transcript(self) -> None:
        ids=selected_source_ids(self.sources)
        if not ids:messagebox.showinfo("未選取","請選取要刪除逐字稿的素材。");return
        warning=self._affected_warning(ids)
        if not messagebox.askyesno("刪除逐字稿",warning+"\n\n逐字稿會移到專案的 .trash；原片保留。是否繼續？",parent=self):return
        try:moved=operator.delete_transcripts(self.product,ids)
        except Exception as exc:messagebox.showerror("刪除失敗",str(exc),parent=self);return
        self._refresh_sources();messagebox.showinfo("完成",f"已移動 {len(moved)} 份逐字稿到 .trash。",parent=self)

    def _remove_source(self) -> None:
        ids=selected_source_ids(self.sources)
        if not ids:messagebox.showinfo("未選取","請選取要移除的素材。");return
        warning=self._affected_warning(ids)
        if not messagebox.askyesno("移除素材",warning+"\n\n原片、逐字稿會移到專案的 .trash，來源紀錄會移除。是否繼續？",parent=self):return
        try:moved=operator.remove_sources(self.product,ids)
        except Exception as exc:messagebox.showerror("移除失敗",str(exc),parent=self);return
        self._refresh_sources();messagebox.showinfo("完成",f"已移動 {len(moved)} 個檔案到 .trash。",parent=self)

    def _edit_tags(self) -> None:
        ids=selected_source_ids(self.sources)
        if len(ids)!=1:messagebox.showinfo("選取一支素材","請選取一支素材後編輯標籤。");return
        sources=operator.load_sources(self.product);source=next((item for item in sources if str(item.get("id"))==ids[0]),None)
        if not source:return
        initial="、".join(str(tag) for tag in source.get("tags",[]))
        value=simpledialog.askstring("素材標籤","用逗號分隔，例如：產品近拍、工廠、使用情境",initialvalue=initial,parent=self)
        if value is None:return
        source["tags"]=[tag.strip() for tag in re.split(r"[,，、\n]",value) if tag.strip()]
        try:operator.write_json(self.product/"sources.json",sources)
        except Exception as exc:messagebox.showerror("儲存失敗",str(exc),parent=self);return
        self._refresh_sources()

    def _edit_transcript(self) -> None:
        if self._busy(): messagebox.showinfo("工作進行中","工作完成前不能修正字幕。"); return
        selected=self.sources.selection()
        if len(selected)!=1: messagebox.showinfo("選擇來源","請在素材表格選取一個已轉錄來源。"); return
        source_id=self.sources.set(selected[0],"source_id")
        source=next((item for item in operator.load_sources(self.product) if str(item.get("id"))==source_id),None)
        if not source: messagebox.showerror("找不到來源",source_id); return
        try:
            path=factory._inside(self.product,source.get("transcript_file"),"transcript_file",True)
            transcript=operator.read_json(path)
            if not isinstance(transcript,list): raise ValueError("逐字稿格式錯誤")
        except Exception as exc: messagebox.showerror("無法開啟字幕",str(exc)); return
        window=tk.Toplevel(self); window.title(f"修正字幕 — {source_id}"); window.geometry("850x480"); window.transient(self); window.grab_set()
        tree=ttk.Treeview(window,columns=("time","approved","text"),show="headings")
        for col,label,width in (("time","時間",130),("approved","狀態",80),("text","字幕",600)):
            tree.heading(col,text=label); tree.column(col,width=width,anchor="w")
        for index,item in enumerate(transcript):
            if isinstance(item,dict): tree.insert("","end",iid=str(index),values=(f"{item.get('start','')}–{item.get('end','')}s","需人工處理" if item.get("needs_review") else "已核准" if item.get("approved") is True else "未核准",item.get("text","")))
        tree.pack(fill="both",expand=True,padx=10,pady=10)
        def edit() -> None:
            chosen=tree.selection()
            if len(chosen)!=1:return
            index=int(chosen[0]); old=str(transcript[index].get("text",""))
            new=simpledialog.askstring("修正字幕","字幕文字：",initialvalue=old,parent=window)
            if new is None or not new.strip() or new.strip()==old:return
            transcript[index].setdefault("original_text",old); transcript[index]["text"]=new.strip(); transcript[index]["approved"]=False
            operator.write_json(path,transcript); tree.set(chosen[0],"text",new.strip()); tree.set(chosen[0],"approved","需人工處理" if transcript[index].get("needs_review") else "未核准")
        ttk.Button(window,text="修正選取字幕",command=edit).pack(pady=(0,10)); tree.bind("<Double-1>",lambda _event:edit())

    def _form_values(self) -> dict[str,Any]:
        result={key:var.get() for key,var in self.brief_vars.items()}
        result["approved_claims"]=self.approved_text.get("1.0","end")
        result["forbidden_claims"]=self.forbidden_text.get("1.0","end")
        return result
    def _choose_music(self) -> None:
        if self._busy(): messagebox.showinfo("工作進行中","工作完成前不能變更配樂。"); return
        value=filedialog.askopenfilename(parent=self,title="選擇配樂",filetypes=[("音訊","*.mp3 *.m4a *.wav *.aac *.flac"),("所有檔案","*")])
        if not value:return
        source=Path(value); product=self.product
        def work():
            directory=product/"music"; directory.mkdir(parents=True,exist_ok=True)
            destination=operator.unique_path(directory,source.name); shutil.copy2(source,destination)
            return destination.relative_to(product).as_posix()
        self._run("正在匯入配樂…",work,lambda relative:self.brief_vars["music_file"].set(relative))
    def _save_brief(self,quiet: bool=False) -> dict[str,Any]:
        if self._busy() and not quiet:
            messagebox.showinfo("工作進行中","工作完成前不能儲存新的需求；目前工作使用啟動當下的內容。")
            return {}
        try:
            brief=validate_brief(self._form_values())
            operator.write_json(self.product/"brief.json",brief)
        except Exception as exc:
            if quiet: raise
            messagebox.showerror("需求儲存失敗",str(exc),parent=self)
            return {}
        if not quiet: messagebox.showinfo("已儲存","需求已儲存；API 金鑰與雲端同意未寫入檔案。")
        self._update_workflow_state()
        return brief
    def _load_brief(self) -> None:
        path=self.product/"brief.json"
        for key,var in self.brief_vars.items():
            default="30" if key=="target_seconds" else "10" if key=="count" else next(iter(LAYOUTS)) if key=="layout" else "下方字幕" if key=="subtitle_mode" else "72" if key=="hook_card_size" else "54" if key in {"subtitle_size","cta_size"} else ""
            var.set(default)
        self.approved_text.delete("1.0","end"); self.forbidden_text.delete("1.0","end")
        if not path.is_file(): return
        try: brief=operator.read_json(path)
        except Exception: return
        for key,var in self.brief_vars.items():
            if key in {"product_terms","include_ranges","exclude_ranges"}:continue
            var.set("" if brief.get(key) is None else str(brief.get(key,"")))
        self.brief_vars["layout"].set(next((k for k,v in LAYOUTS.items() if v==brief.get("layout","blur_fit")),next(iter(LAYOUTS))))
        self.brief_vars["subtitle_mode"].set(next((k for k,v in SUBTITLE_MODES.items() if v==brief.get("subtitle_mode","bottom")),"下方字幕"))
        self.brief_vars["product_terms"].set("、".join(workflow_status.split_product_terms(brief.get("product_terms",[]))))
        self.brief_vars["include_ranges"].set(workflow_status.format_time_ranges(brief.get("include_ranges",[])))
        self.brief_vars["exclude_ranges"].set(workflow_status.format_time_ranges(brief.get("exclude_ranges",[])))
        for widget,key in ((self.approved_text,"approved_claims"),(self.forbidden_text,"forbidden_claims")):
            widget.delete("1.0","end"); widget.insert("1.0","\n".join(brief.get(key,[])))
        self._update_workflow_state()

    def _update_workflow_state(self) -> None:
        if not hasattr(self,"sources"):return
        ready=product_validation_error(self.product) is None
        source_count=len(self.sources.get_children()) if ready else 0
        states=[str(self.sources.set(item,"state")) for item in self.sources.get_children()]
        transcribed=any(workflow_status.source_state_usable(state) for state in states)
        brief_ready=(self.product/"brief.json").is_file() if ready else False
        selected_items=list(self.sources.selection())
        selected=bool(selected_items)
        selected_states=[str(self.sources.set(item,"state")) for item in selected_items]
        selected_usable=selected and all(workflow_status.source_state_usable(state) for state in selected_states)
        draft_ready=bool(self.draft and draft_versions(self.draft))
        completed=[ready,source_count>0,transcribed,brief_ready,selected_usable,draft_ready]
        labels=["建立專案","匯入","轉錄","填需求","選素材","AI 規劃","核准輸出"]
        current=next((index for index,value in enumerate(completed) if not value),len(completed))
        display=[f"【{label}】" if index==current else f"✓ {label}" if index<current else label for index,label in enumerate(labels)]
        self.workflow_text.set(" → ".join(display))
        for index,button in enumerate(self.workflow_buttons):button.configure(text=display[index])
        missing=["請先建立或開啟有效專案","請先匯入影片","請先完成至少一支逐字稿","請先儲存需求","請在素材表選取本次來源","請先完成 AI 規劃"]
        if selected and not selected_usable:missing[4]="選取的素材逐字稿未完成或疑似異常，請重新轉錄或修正"
        self.missing_text.set("" if current>=len(missing) else missing[current])
        instruction="全部流程已完成；可到專案首頁播放與審核成品。" if current>=len(missing) else missing[current]
        guides={"home":f"現在請做：{instruction}","media":"現在請匯入影片，完成後按「本機轉錄」。" if not source_count else "現在請確認逐字稿狀態，完成後選取本次素材。","brief":"現在請填完有 * 的必填欄位，完後按「儲存需求」。","ai":"現在請設定 API 與送出範圍，完後按「AI 規劃」。","output":"現在請選取通過的腳本，完後按「核准選中並渲染」。"}
        for key,value in guides.items():getattr(self,f"{key}_guide").set(value)
        if hasattr(self,"transcribe_button"):
            self.transcribe_button.configure(state="normal" if source_count else "disabled");self.transcribe_reason.set("" if source_count else "需先匯入影片")
        if hasattr(self,"save_brief_button"):self.save_brief_button.configure(state="normal" if ready else "disabled")
        self.brief_reason.set("" if ready else "需先建立專案")
        can_plan=transcribed and brief_ready and selected_usable
        if hasattr(self,"plan_button"):self.plan_button.configure(state="normal" if can_plan else "disabled")
        self.plan_reason.set("" if can_plan else (missing[current] if current<len(missing) else ""))
        if hasattr(self,"render_button"):self.render_button.configure(state="normal" if draft_ready else "disabled")
        self.render_reason.set("" if draft_ready else ("AI 規劃為 0 支，請查看淘汰原因" if self.draft else "需先完成 AI 規劃"))

    def _backend(self): return _module("video_factory_ai_workflow", "ai_workflow.py")
    def _credentials(self):
        path=APP_DIR/"credentials.py"
        return _module("video_factory_credentials", "credentials.py") if path.is_file() else None
    def _forget_key(self) -> None:
        cred=self._credentials()
        if not cred: messagebox.showerror("鑰匙圈","這個安裝缺少鑰匙圈元件。"); return
        try:
            cred.delete_key(); self.remember_var.set(False); self.key_var.set("")
            messagebox.showinfo("鑰匙圈","已刪除記住的 API 金鑰。")
        except Exception as exc: messagebox.showerror("鑰匙圈",str(exc))
    def _plan(self) -> None:
        if self._busy(): messagebox.showinfo("工作進行中","請先等待或取消目前工作。"); return
        try: brief=self._save_brief(quiet=True)
        except ValueError as exc: messagebox.showerror("需求未完成",str(exc)); return
        key=self.key_var.get().strip()
        ids=selected_source_ids(self.sources)
        if not key: messagebox.showerror("API 未設定","請輸入 OpenAI API 金鑰。"); return
        if not self.allow_cloud.get(): messagebox.showerror("尚未同意","請勾選本次送出範圍；未同意時不會呼叫 API。"); return
        if not ids: messagebox.showerror("未選素材","請在素材頁選取本次允許的來源。"); return
        backend=self._backend()
        try:
            checker=getattr(backend,"topic_consistency",None)
            consistency=checker(self.product,{**brief,"allowed_source_ids":ids}) if checker else {"suspicious":False}
        except Exception as exc:
            messagebox.showerror("無法檢查主題",str(exc),parent=self);return
        if consistency.get("suspicious"):
            matched="、".join(consistency.get("matched_terms",[])) or "無"
            message=("選定時段的內容和主題可能不符。\n\n"
                     f"找到的主題／產品詞：{matched}\n"
                     "繼續可能只產出少量或 0 支版本。仍要進行 AI 規劃嗎？")
            if not messagebox.askokcancel("主題一致性提醒",message,parent=self):return
        estimate=workflow_status.estimate_ai(self.product,brief,ids)
        scope=cloud_scope_text(ids,self.include_images.get())
        preflight=(f"{scope}\n\n預估送出片段：{estimate['segment_count']} 個\n"
                   f"預估請求：{estimate['request_count']} 個\n"
                   f"預估 token：{estimate['token_count']:,}\n\n"
                   "預估值供成本判斷，實際用量會依模型回覆變動。只有按下『確定』才會呼叫 API。")
        if not messagebox.askokcancel("確認 AI 規劃與預估用量",preflight,parent=self): return
        if self.remember_var.get():
            cred=self._credentials()
            if cred:
                try: cred.save_key(key)
                except Exception as exc: messagebox.showwarning("鑰匙圈",f"無法儲存到鑰匙圈：{exc}")
        product=self.product; model=self.model_var.get().strip(); include_images=bool(self.include_images.get()); max_requests=int(self.max_requests.get())
        self.allow_cloud.set(False)
        def progress(message: Any):self._progress_callback(message)
        def work(): return call_ai_backend(backend,product=product,brief=brief,api_key=key,model=model,allow_cloud=True,source_ids=ids,include_images=include_images,max_requests=max_requests,progress=progress,cancel_event=self.cancel_event)
        def done(path):
            self.draft_path=Path(path);self.draft=backend.load_draft(self.draft_path);self._show_draft()
            counts=workflow_status.planning_counts(self.draft);reasons=workflow_status.rejection_lines(self.draft)
            requested=int(brief.get("count",0));summary=(f"AI 規劃完成：要求 {requested} 支，無警告通過 {counts['passed']} 支，"
                                                        f"有警告 {counts['warned']} 支，淘汰 {counts['rejected']} 支。")
            self.status.set(f"AI 規劃完成：通過 {counts['passed']}、警告 {counts['warned']}，{datetime.now().strftime('%H:%M')}")
            self._notify("YMB P-Cut AI 規劃完成",summary);self._result_dialog("AI 規劃完成",summary,reasons=reasons)
        def failed(error: Exception):
            workflow_status.append_history(product,{"operation":"ai_plan","condition_summary":{"product":brief.get("product_name"),"ta":brief.get("ta"),"theme":brief.get("theme")},"requested_count":brief.get("count",0),"output_count":0,"request_count":0,"token_count":0,"status":"failed","error":str(error)})
            self._result_dialog("AI 規劃未完成",f"AI 規劃未完成：{error}",reasons=[str(error)])
        self._run("AI 規劃中…",work,done,failed)
    def _show_draft(self) -> None:
        self.versions.delete(*self.versions.get_children())
        clip_lookup={str(c.get("id")):c for c in self.draft.get("clips",[]) if isinstance(c,dict)}
        for item in draft_versions(self.draft):
            seconds=item.get("target_seconds",item.get("content_seconds",item.get("seconds","")))
            version_id=str(item.get("id",item.get("video_id",len(self.versions.get_children()))))
            hook_id=str(item.get("hook_clip_id",item.get("hook","")))
            hook=next((str(c.get("text","")) for c in self.draft.get("clips",[]) if str(c.get("id"))==hook_id),hook_id)
            wanted=[hook_id,*item.get("body_clip_ids",[])]
            ranges="、".join(f"{clip_lookup[x].get('source_id')} {self._timecode(clip_lookup[x].get('start',0))}–{self._timecode(clip_lookup[x].get('end',0))}" for x in wanted if x in clip_lookup)
            warnings="；".join(str(value) for value in item.get("warnings",[]) if value)
            status="有警告" if warnings else "通過"
            self.versions.insert("","end",iid=version_id,values=(version_id,status,item.get("core_theme",item.get("core_theme_id","")),item.get("hypothesis",""),hook,item.get("opening_card",""),ranges,item.get("coherence_score",""),warnings,seconds))
        self._update_workflow_state()
        self.tabs.select(self.output_tab)

    @staticmethod
    def _timecode(value: Any) -> str:
        seconds=max(0,int(float(value)));return f"{seconds//60:02d}:{seconds%60:02d}"

    def _exclude_used_ranges(self) -> None:
        ranges=workflow_status.approved_time_ranges(self.product)
        if not ranges:messagebox.showinfo("沒有已用時段","這個專案還沒有已核准計畫的來源時段。",parent=self);return
        existing=workflow_status.parse_time_ranges(self.brief_vars["exclude_ranges"].get())
        combined={(item.get("source_id"),float(item["start"]),float(item["end"])):item for item in [*existing,*ranges]}
        self.brief_vars["exclude_ranges"].set(workflow_status.format_time_ranges(list(combined.values())))
        self.tabs.select(self.brief_tab)
        messagebox.showinfo("已加入",f"已將 {len(ranges)} 個已用時段加入「排除這些時段」；請按「儲存需求」。",parent=self)
    def _open_draft(self) -> None:
        if self._busy(): messagebox.showinfo("工作進行中","工作完成前不能切換草稿。"); return
        value=filedialog.askopenfilename(parent=self,title="重新開啟 AI 草稿",initialdir=self.product/"plans",filetypes=[("AI 草稿","ai_draft.json"),("JSON","*.json")])
        if not value:return
        path=Path(value).resolve()
        try:
            if not path_is_inside(path,self.product): raise ValueError("草稿必須位於目前產品資料夾內。")
            backend=self._backend(); draft=backend.load_draft(path)
            if draft.get("status")!="draft": raise ValueError("只能重新開啟尚未核准的 AI 草稿。")
        except Exception as exc: messagebox.showerror("無法開啟草稿",str(exc)); return
        self.draft_path=path; self.draft=draft; self._show_draft()
    def _version(self) -> dict[str,Any]|None:
        selected=self.versions.selection()
        if not selected:return None
        vid=self.versions.set(selected[0],"video_id")
        return next((v for v in draft_versions(self.draft) if str(v.get("id",v.get("video_id")))==vid),None)
    def _details(self) -> None:
        item=self._version()
        if not item: messagebox.showinfo("未選取","請先選一個腳本。"); return
        sequence=item.get("sequence",item.get("clips",[]))
        if not sequence and item.get("hook_clip_id"):
            wanted=[item.get("hook_clip_id"),*item.get("body_clip_ids",[])]
            lookup={str(c.get("id")):c for c in self.draft.get("clips",[]) if isinstance(c,dict)}
            sequence=[lookup[str(clip_id)] for clip_id in wanted if str(clip_id) in lookup]
        lines=[f"Hook：{item.get('hook',item.get('hook_clip_id',''))}",f"開頭大字卡：{item.get('opening_card','')}",f"大字卡狀態：{item.get('opening_card_note') or '原始內容'}",f"語意連貫度：{item.get('coherence_score','')} / 5",f"連貫度理由：{item.get('coherence_reason','')}",f"提醒：{'；'.join(item.get('warnings',[])) or '無'}",f"測試假設：{item.get('hypothesis','')}",f"選片理由：{item.get('reason','')}",""]
        assignments=item.get("cell_assignments",[])
        if isinstance(assignments,list):
            for cell in assignments:
                if isinstance(cell,dict):lines.append(f"{cell.get('role','')}：{cell.get('clip_id','')} — {cell.get('reason','')}")
            lines.append("")
        for clip in sequence if isinstance(sequence,list) else []:
            lines.append(f"{clip.get('source_id','')}  {clip.get('start','')}–{clip.get('end','')}s\n{clip.get('text','')}\n宣稱依據：{clip.get('claim_id',clip.get('claim_ref','—'))}")
        messagebox.showinfo("腳本與來源細節","\n\n".join(lines),parent=self)

    def _edit_opening_card(self) -> None:
        item=self._version()
        if not item or not self.draft_path:messagebox.showinfo("未選取","請先選一個腳本。");return
        text=simpledialog.askstring("修改開頭大字卡","限 16 字，且只能改寫 Hook 已說過的內容：",initialvalue=str(item.get("opening_card","")),parent=self)
        if text is None:return
        try:
            self._backend().update_opening_card(self.draft_path,str(item.get("id")),text)
            self.draft=self._backend().load_draft(self.draft_path);self._show_draft()
        except Exception as exc:messagebox.showerror("無法修改",str(exc),parent=self)
    def _open_source(self) -> None:
        item=self._version()
        if not item:return
        seq=item.get("sequence",item.get("clips",[]))
        if not seq and item.get("hook_clip_id"):
            seq=[c for c in self.draft.get("clips",[]) if str(c.get("id"))==str(item.get("hook_clip_id"))]
        if isinstance(seq,list) and seq:
            rel=seq[0].get("source_file")
            if rel:self._open_path(self.product/rel)
    def _preview_layout(self) -> None:
        if self._busy():
            messagebox.showinfo("工作進行中", "請先等待目前工作完成。")
            return
        item=self._version()
        if not item:
            messagebox.showinfo("未選取", "請選一個腳本，預覽開頭片段的直式構圖。")
            return
        clips={str(c.get("id")):c for c in self.draft.get("clips",[]) if isinstance(c,dict)}
        clip=clips.get(str(item.get("hook_clip_id")))
        if clip is None:
            messagebox.showerror("無法預覽", "草稿缺少來源片段。")
            return
        product=self.product
        source_file=str(clip["source_file"])
        second=(float(clip["start"])+float(clip["end"]))/2
        layout=self.draft.get("brief",{}).get("layout","blur_fit")
        self._run("產生草稿構圖預覽（不呼叫 AI）…",
                  lambda:factory.preview_frame(product,source_file,second,layout=layout),
                  lambda path:self._open_path(Path(path)))

    def _approve_render(self) -> None:
        if self._busy(): messagebox.showinfo("工作進行中","請先等待或取消目前工作。"); return
        if not self.draft_path: messagebox.showinfo("沒有草稿","請先完成 AI 規劃。"); return
        ids=[self.versions.set(i,"video_id") for i in self.versions.selection()]
        if not ids: messagebox.showinfo("未選取","只會核准您選取的腳本；請至少選一項。"); return
        if not messagebox.askokcancel("核准並渲染","核准會立即寫入所選腳本與對應逐字稿。渲染開始後，取消會等目前 FFmpeg 工作安全完成，不會強制中斷檔案。",parent=self): return
        backend=self._backend(); product=self.product; draft_path=self.draft_path
        def work():
            if self.cancel_event.is_set(): raise RuntimeError("已取消，尚未核准或渲染。")
            plan=backend.approve_draft(product,draft_path,ids)
            if self.cancel_event.is_set(): raise RuntimeError("已取消，尚未開始渲染。")
            return factory.render(product,str(Path(plan).resolve().relative_to(product.resolve())),progress=self._progress_callback)
        self.render_started_at=time.time();self._run("核准並在本機渲染…",work,self._render_done,self._render_failed)

    def _render_done(self,path: Path|str) -> None:
        manifest_path=Path(path);manifest=operator.read_json(manifest_path)
        records=manifest.get("videos",[]) if isinstance(manifest,dict) else []
        passed=sum(1 for item in records if isinstance(item,dict) and item.get("status")=="rendered")
        failed=[str(item.get("error") or item.get("video_id") or "未知原因") for item in records if isinstance(item,dict) and item.get("status")!="rendered"]
        summary=f"渲染完成：已產出 {passed} 支，{len(failed)} 支未通過。"
        self.status.set(f"渲染完成：{passed} 支，{datetime.now().strftime('%H:%M')}")
        self._refresh_home_outputs(self.product);self._notify("YMB P-Cut 渲染完成",summary)
        self._result_dialog("渲染完成",summary,reasons=failed,folder=manifest_path.parent)
        self.render_started_at=None

    def _render_failed(self,error: Exception) -> None:
        reasons=[str(error)];folder=None
        try:
            folder=operator.latest_render_directory(self.product)
            if self.render_started_at and (folder/"manifest.json").stat().st_mtime+1 < self.render_started_at:raise ValueError("本次沒有建立 manifest")
            manifest=operator.read_json(folder/"manifest.json")
            records=manifest.get("videos",[]) if isinstance(manifest,dict) else []
            detailed=[str(item.get("error")) for item in records if isinstance(item,dict) and item.get("error")]
            if detailed:reasons=detailed
            summary=workflow_status.render_result_summary(records)
            self._result_dialog("渲染完成",summary["text"],reasons=reasons,folder=folder);self.render_started_at=None;return
        except Exception:pass
        self._result_dialog("渲染未完成",f"成功 0 支、失敗 {len(reasons)} 支",reasons=reasons,folder=folder)
        self.render_started_at=None
    def _rerender_plan(self) -> None:
        if self._busy(): messagebox.showinfo("工作進行中","請先等待或取消目前工作。"); return
        value=filedialog.askopenfilename(parent=self,title="選擇已核准計畫",initialdir=self.product/"plans",filetypes=[("已核准計畫","plan.json"),("JSON","*.json")])
        if not value:return
        product=self.product
        try: relative=validated_plan_relative(product,Path(value))
        except Exception as exc: messagebox.showerror("無法重新輸出",str(exc)); return
        if not messagebox.askokcancel("重新輸出","將使用既有已核准計畫重新渲染；不會呼叫 AI，也不會重新核准逐字稿。factory 仍會確認目前片段批准狀態。",parent=self):return
        self.render_started_at=time.time();self._run("重新渲染已核准計畫…",lambda:factory.render(product,relative,progress=self._progress_callback),self._render_done,self._render_failed)
    def _open_path(self,path: Path) -> None:
        path.mkdir(parents=True,exist_ok=True) if not path.suffix and not path.exists() else None
        if sys.platform=="darwin": subprocess.Popen(["open",str(path)],stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
        elif sys.platform=="win32": os.startfile(str(path))
        else: messagebox.showinfo("位置",str(path))
    def _doctor(self) -> None:
        doctor=_module("video_factory_doctor","doctor.py")
        def done(results):
            text="\n".join(f"{'✓' if x['ok'] else '✗'} {x['name']}：{x['detail']}" for x in results)
            messagebox.showinfo("環境檢查",text,parent=self)
        self._run("環境檢查中…",doctor.run_check,done)
    def _cancel(self) -> None:
        if self.worker and self.worker.is_alive(): self.cancel_event.set(); self.status.set("正在安全停止；目前步驟完成後會離開…")
    def _close(self) -> None:
        if self.worker and self.worker.is_alive():
            if not messagebox.askyesno("工作仍在進行","要標記取消並等待目前步驟安全停止嗎？",parent=self): return
            self.closing_requested = True; self.cancel_event.set(); self.status.set("正在安全停止…")
            self.after(250,self._poll_close); return
        self.destroy()

    def _poll_close(self) -> None:
        if self.worker and self.worker.is_alive():
            self.after(250,self._poll_close)
        else:
            self.destroy()


def main() -> int:
    app=VideoFactoryApp()
    cred=app._credentials()
    if cred:
        try:
            saved=cred.load_key()
            if saved: app.key_var.set(saved); app.remember_var.set(True)
        except Exception: pass
    app.mainloop(); return 0


if __name__ == "__main__": raise SystemExit(main())
