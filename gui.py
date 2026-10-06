#!/usr/bin/env python3
"""Native macOS Tk interface for the local-first video factory."""
from __future__ import annotations

import importlib.util
import json
import queue
import re
import shutil
import subprocess
import sys
import threading
from pathlib import Path
from typing import Any, Callable

import tkinter as tk
from tkinter import filedialog, messagebox, simpledialog, ttk

APP_DIR = Path(__file__).resolve().parent
LAYOUTS = {"模糊背景＋完整畫面":"blur_fit", "中央裁切滿版":"center_crop"}
SUBTITLE_MODES = {"下方字幕":"bottom", "上方字幕":"top", "不燒字幕":"off"}
PRODUCT_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{0,63}")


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
    except (TypeError,ValueError) as exc: raise ValueError("字幕與 CTA 大小須為整數。") from exc
    if not 20<=subtitle_size<=120 or not 20<=cta_size<=120: raise ValueError("字幕與 CTA 大小須介於 20 到 120。")
    brief.update({
        "layout": layout,
        "subtitle_mode": subtitle_mode,
        "subtitle_size": subtitle_size,
        "cta_size": cta_size,
        "target_seconds": seconds,
        "count": count,
        "approved_claims": clean_lines(str(values.get("approved_claims", ""))),
        "forbidden_claims": clean_lines(str(values.get("forbidden_claims", ""))),
        "music_file": str(values.get("music_file", "")).strip() or None,
        "product_terms": [term.strip() for term in re.split(r"[,，\n]",str(values.get("product_terms", ""))) if term.strip()],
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
        self._make_ui()
        self.after(80, self._drain_queue)
        self._load_products()

    def _make_ui(self) -> None:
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
        self.workflow_text=tk.StringVar(value="建立專案 → 匯入 → 轉錄 → 填需求 → 選素材 → AI 規劃 → 核准輸出")
        ttk.Label(self,textvariable=self.workflow_text,anchor="center",padding=(10,2),foreground="#1b5e20").pack(fill="x")
        self.missing_text=tk.StringVar(value="")
        ttk.Label(self,textvariable=self.missing_text,anchor="w",padding=(10,2),foreground="#9a5b00").pack(fill="x")
        ttk.Label(self, textvariable=self.status, anchor="w", padding=(10, 5)).pack(fill="x", side="bottom")
        self.tabs = ttk.Notebook(self); self.tabs.pack(fill="both", expand=True, padx=10, pady=4)
        self.media_tab = ttk.Frame(self.tabs, padding=10)
        self.brief_tab = ttk.Frame(self.tabs, padding=10)
        self.ai_tab = ttk.Frame(self.tabs, padding=10)
        self.output_tab = ttk.Frame(self.tabs, padding=10)
        for frame, label in ((self.media_tab,"素材"),(self.brief_tab,"需求與產品"),(self.ai_tab,"AI 設定"),(self.output_tab,"腳本與成片")):
            self.tabs.add(frame, text=label)
        self._media_ui(); self._brief_ui(); self._ai_ui(); self._output_ui()

    def _media_ui(self) -> None:
        buttons = ttk.Frame(self.media_tab); buttons.pack(fill="x", pady=(0, 8))
        self.import_file_button=ttk.Button(buttons, text="匯入影片…", command=self._import_files); self.import_file_button.pack(side="left")
        self.import_folder_button=ttk.Button(buttons, text="匯入資料夾…", command=self._import_folder); self.import_folder_button.pack(side="left", padx=6)
        self.transcribe_button=ttk.Button(buttons, text="本機轉錄", command=self._transcribe); self.transcribe_button.pack(side="left")
        ttk.Button(buttons, text="重新轉錄選取來源", command=self._retranscribe).pack(side="left",padx=4)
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
        self.brief_vars: dict[str, tk.StringVar] = {}
        form = ttk.Frame(self.brief_tab); form.pack(fill="x")
        fields = (("brand","品牌"),("product_name","產品名稱"),("product_id","產品代號"),("product_terms","產品詞彙（用逗號或換行分隔）"),("ta","目標受眾（TA）"),("theme","主題"),("direction","內容方向"),("cta","CTA"),("target_seconds","秒數 8–180"),("count","數量 1–300"),("music_file","配樂（選填）"))
        for row,(key,label) in enumerate(fields):
            ttk.Label(form,text=label).grid(row=row,column=0,sticky="w",pady=3)
            var=tk.StringVar(); self.brief_vars[key]=var
            ttk.Entry(form,textvariable=var,width=72).grid(row=row,column=1,sticky="ew",padx=8,pady=3)
            if key=="music_file": ttk.Button(form,text="選擇配樂…",command=self._choose_music).grid(row=row,column=2,sticky="w")
        self.brief_vars["target_seconds"].set("30"); self.brief_vars["count"].set("10")
        ttk.Label(form,text="直式構圖").grid(row=len(fields),column=0,sticky="w")
        self.brief_vars["layout"]=tk.StringVar(value=next(iter(LAYOUTS)))
        ttk.Combobox(form,textvariable=self.brief_vars["layout"],values=list(LAYOUTS),state="readonly").grid(row=len(fields),column=1,sticky="ew",padx=8)
        ttk.Label(form,text="中央裁切可能裁掉側邊人物／產品；請先預覽。不是講者追蹤。",wraplength=600).grid(row=len(fields)+1,column=1,sticky="w")
        ttk.Label(form,text="字幕模式").grid(row=len(fields)+2,column=0,sticky="w",pady=3)
        self.brief_vars["subtitle_mode"]=tk.StringVar(value="下方字幕")
        ttk.Combobox(form,textvariable=self.brief_vars["subtitle_mode"],values=list(SUBTITLE_MODES),state="readonly").grid(row=len(fields)+2,column=1,sticky="ew",padx=8)
        size_row=ttk.Frame(form); size_row.grid(row=len(fields)+3,column=1,sticky="w",padx=8,pady=3)
        self.brief_vars["subtitle_size"]=tk.StringVar(value="54"); self.brief_vars["cta_size"]=tk.StringVar(value="54")
        ttk.Label(form,text="字體大小").grid(row=len(fields)+3,column=0,sticky="w")
        ttk.Label(size_row,text="字幕").pack(side="left"); ttk.Spinbox(size_row,from_=20,to=120,textvariable=self.brief_vars["subtitle_size"],width=6).pack(side="left",padx=(4,12))
        ttk.Label(size_row,text="CTA").pack(side="left"); ttk.Spinbox(size_row,from_=20,to=120,textvariable=self.brief_vars["cta_size"],width=6).pack(side="left",padx=4)
        form.columnconfigure(1,weight=1)
        text_frame=ttk.Frame(self.brief_tab); text_frame.pack(fill="both",expand=True,pady=8)
        ttk.Label(text_frame,text="核准說法（每行一項）").grid(row=0,column=0,sticky="w")
        ttk.Label(text_frame,text="禁用說法（每行一項）").grid(row=0,column=1,sticky="w")
        self.approved_text=tk.Text(text_frame,height=7,width=36,wrap="word"); self.forbidden_text=tk.Text(text_frame,height=7,width=36,wrap="word")
        self.approved_text.grid(row=1,column=0,sticky="nsew",padx=(0,4)); self.forbidden_text.grid(row=1,column=1,sticky="nsew",padx=(4,0))
        text_frame.columnconfigure(0,weight=1); text_frame.columnconfigure(1,weight=1); text_frame.rowconfigure(1,weight=1)
        self.save_brief_button=ttk.Button(self.brief_tab,text="儲存需求",command=self._save_brief); self.save_brief_button.pack(anchor="e")

    def _ai_ui(self) -> None:
        grid=ttk.Frame(self.ai_tab); grid.pack(fill="x")
        ttk.Label(grid,text="OpenAI API 金鑰").grid(row=0,column=0,sticky="w",pady=5)
        self.key_var=tk.StringVar(); ttk.Entry(grid,textvariable=self.key_var,show="•",width=55).grid(row=0,column=1,sticky="ew",padx=8)
        self.remember_var=tk.BooleanVar(value=False); ttk.Checkbutton(grid,text="記住到 macOS 鑰匙圈",variable=self.remember_var).grid(row=0,column=2,sticky="w")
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
        self.plan_button=ttk.Button(actions,text="AI 規劃…",command=self._plan); self.plan_button.pack(side="left")
        ttk.Button(actions,text="取消目前工作",command=self._cancel).pack(side="left",padx=8)
        self.api_state=ttk.Label(actions,text="API 未設定",foreground="#b00020"); self.api_state.pack(side="left",padx=15)
        self.key_var.trace_add("write",lambda *_: self.api_state.configure(text="API 已設定（未送出）" if self.key_var.get().strip() else "API 未設定",foreground="#207020" if self.key_var.get().strip() else "#b00020"))

    def _output_ui(self) -> None:
        actions=ttk.Frame(self.output_tab); actions.pack(fill="x",pady=(0,8))
        ttk.Button(actions,text="查看細節",command=self._details).pack(side="left")
        ttk.Button(actions,text="開啟原片",command=self._open_source).pack(side="left",padx=6)
        ttk.Button(actions,text="構圖預覽",command=self._preview_layout).pack(side="left",padx=4)
        self.render_button=ttk.Button(actions,text="核准選中並渲染",command=self._approve_render); self.render_button.pack(side="left")
        actions=ttk.Frame(self.output_tab); actions.pack(fill="x",pady=(0,8))
        ttk.Button(actions,text="重新開啟草稿…",command=self._open_draft).pack(side="left",padx=6)
        ttk.Button(actions,text="重新輸出已核准計畫…",command=self._rerender_plan).pack(side="left")
        ttk.Button(actions,text="開啟成品資料夾",command=lambda:self._open_path(operator.latest_render_directory(self.product))).pack(side="right")
        cols=("video_id","core_theme","hypothesis","hook","seconds")
        self.versions=ttk.Treeview(self.output_tab,columns=cols,show="headings",selectmode="extended")
        for col,label,width in (("video_id","影片 ID",130),("core_theme","核心主題",170),("hypothesis","測試假設",260),("hook","Hook",330),("seconds","秒數",70)):
            self.versions.heading(col,text=label); self.versions.column(col,width=width,anchor="w")
        self.versions.pack(fill="both",expand=True)
        ttk.Label(self.output_tab,text="可選模糊背景或中央裁切；構圖預覽僅顯示開頭片段，不含字幕。成片保留原聲，可選配樂並加入字幕；目前統一輸出 1080×1920 MP4。本版本不提供 AI 配音。",wraplength=950).pack(anchor="w",pady=(8,0))

    def _post(self, fn: Callable[[],None]) -> None: self.ui_queue.put(fn)
    def _busy(self) -> bool: return bool(self.worker and self.worker.is_alive())
    def _drain_queue(self) -> None:
        try:
            while True: self.ui_queue.get_nowait()()
        except queue.Empty: pass
        self.after(80,self._drain_queue)
    def _run(self,label: str,work: Callable[[],Any],done: Callable[[Any],None]|None=None) -> None:
        if self._busy(): messagebox.showinfo("工作進行中","請先等待或取消目前工作。"); return
        self.cancel_event.clear(); self.status.set(label); self.product_combo.configure(state="disabled")
        def finish(result: Any=None, error: Exception|None=None) -> None:
            self.product_combo.configure(state="readonly")
            if error is not None: self.status.set("未完成"); messagebox.showerror("未完成",str(error))
            else:
                try: done(result) if done else None; self.status.set("完成")
                except Exception as exc: self.status.set("未完成"); messagebox.showerror("未完成",str(exc))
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
        if broken:
            names="\n".join(f"{path.name}：{error}" for path,error in broken)
            messagebox.showwarning("略過殘缺專案",f"下列資料夾未加入專案選單；為避免覆蓋既有資料，未自動建立空設定：\n{names}",parent=self)
    def _select_product(self) -> None:
        if self._busy(): messagebox.showinfo("工作進行中","工作完成前不能切換產品。"); self.product_combo.set(str(self.product)); return
        self.product=Path(self.product_combo.get()).resolve(); project_store.remember_project(self.product); self.draft_path=None; self.draft={}; self.versions.delete(*self.versions.get_children())
        self.allow_cloud.set(False); self.include_images.set(False); self._refresh_sources(); self._load_brief()
    def _new_product(self) -> None:
        name=simpledialog.askstring("新增專案","專案資料夾名稱（英數、底線或連字號）：",parent=self)
        if not name: return
        if not PRODUCT_ID.fullmatch(name): messagebox.showerror("名稱不正確","請使用英數、底線或連字號。"); return
        path=self.products_dir/name
        self._run("建立專案…",lambda: factory.init_product(path),lambda _r:self._load_products())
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
                    state=f"{pending} 段需處理" if pending else "已完成"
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
        terms=[term.strip() for term in re.split(r"[,，\n]",term_var.get() if term_var else "") if term.strip()]
        self._run("本機轉錄中（資料不會上傳）…",lambda:factory.transcribe(product,product_terms=terms),self._transcribe_done)
    def _transcribe_done(self, report) -> None:
        self._refresh_sources()
        if not isinstance(report,dict): return
        failed=report.get("failed",[])
        pending=sum(item.get("count",0) for item in report.get("needs_review",[]))
        text=f"轉錄完成 {len(report.get('completed',[]))} 支；略過 {len(report.get('skipped',[]))} 支；失敗 {len(failed)} 支；{pending} 段需人工處理。\n標示需人工處理的片段不會提供給 AI。"
        if failed:
            text+="\n"+"\n".join(f"{item.get('source_id')}: {item.get('error')}" for item in failed)
            messagebox.showwarning("轉錄部分完成",text,parent=self)
        else: messagebox.showinfo("轉錄完成",text,parent=self)

    def _retranscribe(self) -> None:
        if self._busy():
            messagebox.showinfo("工作進行中", "請先等待目前工作完成。")
            return
        ids=selected_source_ids(self.sources)
        if not ids:
            messagebox.showinfo("未選取", "請選擇要重新轉錄的來源。")
            return
        if not messagebox.askokcancel("重新轉錄", "將重新產生詞級時間碼並切成最長8秒片段。成功後先備份舊逐字稿，再替換為未核准的新逐字稿；相關舊草稿可能失效，需要重新規劃。原片不會修改。",parent=self):
            return
        product=self.product
        brief_vars=getattr(self,"brief_vars",{})
        term_var=brief_vars.get("product_terms")
        terms=[term.strip() for term in re.split(r"[,，\n]",term_var.get() if term_var else "") if term.strip()]
        def work():
            kwargs={"source_ids":ids,"force":True}
            if terms:kwargs["product_terms"]=terms
            return factory.transcribe(product,**kwargs)
        self._run("重新轉錄選取來源…",work,self._transcribe_done)

    def _affected_warning(self, ids: list[str]) -> str:
        affected=operator.affected_drafts(self.product,ids)
        if not affected:return "沒有找到會受影響的既有草稿或計畫。"
        shown="\n".join(f"• {value}" for value in affected[:8])
        extra=f"\n…另有 {len(affected)-8} 個" if len(affected)>8 else ""
        return f"下列 {len(affected)} 個草稿或計畫會失效：\n{shown}{extra}"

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
            default="30" if key=="target_seconds" else "10" if key=="count" else next(iter(LAYOUTS)) if key=="layout" else "下方字幕" if key=="subtitle_mode" else "54" if key in {"subtitle_size","cta_size"} else ""
            var.set(default)
        self.approved_text.delete("1.0","end"); self.forbidden_text.delete("1.0","end")
        if not path.is_file(): return
        try: brief=operator.read_json(path)
        except Exception: return
        for key,var in self.brief_vars.items(): var.set("" if brief.get(key) is None else str(brief.get(key,"")))
        self.brief_vars["layout"].set(next((k for k,v in LAYOUTS.items() if v==brief.get("layout","blur_fit")),next(iter(LAYOUTS))))
        self.brief_vars["subtitle_mode"].set(next((k for k,v in SUBTITLE_MODES.items() if v==brief.get("subtitle_mode","bottom")),"下方字幕"))
        self.brief_vars["product_terms"].set("、".join(brief.get("product_terms",[])))
        for widget,key in ((self.approved_text,"approved_claims"),(self.forbidden_text,"forbidden_claims")):
            widget.delete("1.0","end"); widget.insert("1.0","\n".join(brief.get(key,[])))
        self._update_workflow_state()

    def _update_workflow_state(self) -> None:
        if not hasattr(self,"sources"):return
        ready=product_validation_error(self.product) is None
        source_count=len(self.sources.get_children()) if ready else 0
        states=[str(self.sources.set(item,"state")) for item in self.sources.get_children()]
        transcribed=any(state=="已完成" for state in states)
        brief_ready=(self.product/"brief.json").is_file() if ready else False
        selected=bool(self.sources.selection())
        draft_ready=bool(self.draft and draft_versions(self.draft))
        completed=[ready,source_count>0,transcribed,brief_ready,selected,draft_ready]
        labels=["建立專案","匯入","轉錄","填需求","選素材","AI 規劃","核准輸出"]
        current=next((index for index,value in enumerate(completed) if not value),len(completed))
        self.workflow_text.set(" → ".join((f"【{label}】" if index==current else f"✓ {label}" if index<current else label) for index,label in enumerate(labels)))
        missing=["請先建立或開啟有效專案","請先匯入影片","請先完成至少一支逐字稿","請先儲存需求","請在素材表選取本次來源","請先完成 AI 規劃"]
        self.missing_text.set("" if current>=len(missing) else missing[current])
        if hasattr(self,"transcribe_button"):self.transcribe_button.configure(state="normal" if source_count else "disabled")
        if hasattr(self,"save_brief_button"):self.save_brief_button.configure(state="normal" if ready else "disabled")
        if hasattr(self,"plan_button"):self.plan_button.configure(state="normal" if transcribed and brief_ready and selected else "disabled")
        if hasattr(self,"render_button"):self.render_button.configure(state="normal" if draft_ready else "disabled")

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
        scope=cloud_scope_text(ids,self.include_images.get())
        if not messagebox.askokcancel("確認本次送出範圍",scope+"\n\n只有按下『確定』才會呼叫 API。",parent=self): return
        if self.remember_var.get():
            cred=self._credentials()
            if cred:
                try: cred.save_key(key)
                except Exception as exc: messagebox.showwarning("鑰匙圈",f"無法儲存到鑰匙圈：{exc}")
        backend=self._backend(); product=self.product; model=self.model_var.get().strip(); include_images=bool(self.include_images.get()); max_requests=int(self.max_requests.get())
        self.allow_cloud.set(False)
        def progress(message: Any): self._post(lambda:self.status.set(str(message)))
        def work(): return call_ai_backend(backend,product=product,brief=brief,api_key=key,model=model,allow_cloud=True,source_ids=ids,include_images=include_images,max_requests=max_requests,progress=progress,cancel_event=self.cancel_event)
        def done(path): self.draft_path=Path(path); self.draft=backend.load_draft(self.draft_path); self._show_draft()
        self._run("AI 規劃中…",work,done)
    def _show_draft(self) -> None:
        self.versions.delete(*self.versions.get_children())
        for item in draft_versions(self.draft):
            seconds=item.get("target_seconds",item.get("content_seconds",item.get("seconds","")))
            version_id=str(item.get("id",item.get("video_id",len(self.versions.get_children()))))
            hook_id=str(item.get("hook_clip_id",item.get("hook","")))
            hook=next((str(c.get("text","")) for c in self.draft.get("clips",[]) if str(c.get("id"))==hook_id),hook_id)
            self.versions.insert("","end",iid=version_id,values=(version_id,item.get("core_theme",item.get("core_theme_id","")),item.get("hypothesis",""),hook,seconds))
        self._update_workflow_state()
        self.tabs.select(self.output_tab)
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
        lines=[f"Hook：{item.get('hook',item.get('hook_clip_id',''))}",f"測試假設：{item.get('hypothesis','')}",f"選片理由：{item.get('reason','')}",""]
        for clip in sequence if isinstance(sequence,list) else []:
            lines.append(f"{clip.get('source_id','')}  {clip.get('start','')}–{clip.get('end','')}s\n{clip.get('text','')}\n宣稱依據：{clip.get('claim_id',clip.get('claim_ref','—'))}")
        messagebox.showinfo("腳本與來源細節","\n\n".join(lines),parent=self)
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
            return factory.render(product,str(Path(plan).resolve().relative_to(product.resolve())))
        self._run("核准並在本機渲染…",work,lambda path:self._open_path(Path(path)))
    def _rerender_plan(self) -> None:
        if self._busy(): messagebox.showinfo("工作進行中","請先等待或取消目前工作。"); return
        value=filedialog.askopenfilename(parent=self,title="選擇已核准計畫",initialdir=self.product/"plans",filetypes=[("已核准計畫","plan.json"),("JSON","*.json")])
        if not value:return
        product=self.product
        try: relative=validated_plan_relative(product,Path(value))
        except Exception as exc: messagebox.showerror("無法重新輸出",str(exc)); return
        if not messagebox.askokcancel("重新輸出","將使用既有已核准計畫重新渲染；不會呼叫 AI，也不會重新核准逐字稿。factory 仍會確認目前片段批准狀態。",parent=self):return
        self._run("重新渲染已核准計畫…",lambda:factory.render(product,relative),lambda path:self._open_path(Path(path)))
    def _open_path(self,path: Path) -> None:
        path.mkdir(parents=True,exist_ok=True) if not path.suffix and not path.exists() else None
        if sys.platform=="darwin": subprocess.Popen(["open",str(path)],stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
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
