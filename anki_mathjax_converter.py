#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Anki 闪卡 CSV LaTeX -> MathJax 清理与合并转换工具（支持 Anki 2.1.54+ 文件头指令）

支持 GUI（图形界面）和 CLI（命令行）两种使用方式：
- 直接运行（或双击 启动转换工具.bat）：打开图形界面，可可视化编辑每个文件的牌组/子牌组（::）与标签，
  并支持一键合并为带 Anki 2.1.54+ 文件头（#separator / #html / #deck column / #tags column）的单个 CSV。
- 命令行运行：
  python anki_mathjax_converter.py <CSV文件或文件夹> [-m [合并文件名.csv]] [--parent-deck 父牌组] [--tags "标签1 标签2"] [-o 输出目录] [-r]
"""

from __future__ import annotations

import argparse
import csv
import os
import re
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Dict, List, Optional, Tuple


DEFAULT_OUTPUT_SUBDIR = "Anki_MathJax闪卡"
DEFAULT_MERGED_FILENAME = "Anki合并闪卡_MathJax.csv"

# 匹配 Anki 2.1.54+ 顶部文件头注释指令，例如 #separator:comma, #html:false, #deck column:3
ANKI_HEADER_RE = re.compile(r"^#([a-zA-Z][a-zA-Z0-9_ ]*)\s*:\s*(.*)$")


@dataclass
class ConversionOptions:
    escape_lt_gt: bool = True          # 公式内 < > 转为 \lt \gt，防止 Anki HTML 解析冲突
    convert_legacy_tags: bool = True   # 兼容旧版 Anki [latex]/[$]/[$$] 标签
    cloze_safe_braces: bool = False    # 将公式内 }} 拆为 } }，兼容 Cloze 填空模板
    newline_to_br: bool = False        # HTML 模式：将单元格内换行转为 <br>（对应 #html:true）
    write_anki_headers: bool = True    # 写入 Anki 2.1.54+ 文件头注释指令
    notetype: str = ""                 # 可选 #notetype:xxx（留空则在 Anki 导入界面自选）
    output_utf8_bom: bool = False      # 仅在未写入 Anki # 文件头时可选 BOM（带 # 文件头强制纯 UTF-8 防 BOM 破坏首行识别）


@dataclass
class FileEntry:
    """单个待处理 CSV 文件及其牌组/标签配置。"""
    src_path: Path
    deck: str = ""
    tags: str = ""

    def __post_init__(self) -> None:
        if not self.deck:
            self.deck = normalize_deck_name(self.src_path.stem) or self.src_path.stem
        else:
            self.deck = normalize_deck_name(self.deck) or self.src_path.stem
        self.tags = normalize_tags(self.tags)


@dataclass
class FileResult:
    src_path: Path
    out_path: Optional[Path]
    deck: str
    tags: str
    row_count: int
    formula_count: int
    cleaned_rows: List[List[str]] = field(default_factory=list)
    warnings: List[str] = field(default_factory=list)
    error: Optional[str] = None


@dataclass
class MergeResult:
    out_path: Path
    file_results: List[FileResult]
    total_rows: int
    total_formulas: int
    deck_column: int
    tags_column: int
    headers_written: List[str]


# ============================ 牌组与标签规范化 ============================

def normalize_deck_name(deck: str, fallback: str = "") -> str:
    """
    规范化 Anki 牌组/子牌组名称：
    - 将中文双冒号 '：：' 自动替换为 Anki 标准子牌组分隔符 '::'
    - 去除每一层级首尾多余空格（避免 Anki 生成带首尾空格的牌组名）
    - 过滤空的层级（例如 '大学物理::::热学' -> '大学物理::热学'）
    """
    if not deck:
        return fallback
    cleaned = deck.replace("：：", "::").strip()
    parts = [p.strip() for p in cleaned.split("::") if p.strip()]
    if not parts:
        return fallback
    return "::".join(parts)


def prepend_parent_deck(current_deck: str, parent_deck: str) -> str:
    """为当前牌组添加父牌组前缀（支持多级父牌组，如 '期末::大物'）。"""
    parent = normalize_deck_name(parent_deck)
    curr = normalize_deck_name(current_deck)
    if not parent:
        return curr
    if not curr:
        return parent
    # 若已经以该父牌组开头则不重复添加
    if curr == parent or curr.startswith(parent + "::"):
        return curr
    return f"{parent}::{curr}"


def strip_top_parent_deck(current_deck: str) -> str:
    """剥离最顶层的一级父牌组；若只有一级则保持不变。"""
    curr = normalize_deck_name(current_deck)
    parts = curr.split("::")
    if len(parts) <= 1:
        return curr
    return "::".join(parts[1:])


def rename_deck_prefix(current_deck: str, old_prefix: str, new_prefix: str) -> str:
    """将牌组树中的某个父节点（或完整牌组）重命名，保持其下所有子牌组结构。"""
    curr = normalize_deck_name(current_deck)
    old_p = normalize_deck_name(old_prefix)
    new_p = normalize_deck_name(new_prefix)
    if not old_p or not new_p:
        return curr
    if curr == old_p:
        return new_p
    if curr.startswith(old_p + "::"):
        suffix = curr[len(old_p) + 2:]
        return f"{new_p}::{suffix}"
    return curr


def normalize_tags(tags: str) -> str:
    """
    规范化 Anki 标签字符串：
    - 支持空格、英文/中文逗号、英文/中文分号分隔，统一转为单个空格分隔
    - 支持层级标签（如 科目::物理），清理 '：：' 为 '::'
    - 自动去重并保持原有顺序
    """
    if not tags:
        return ""
    cleaned = tags.replace("：：", "::")
    raw_tokens = re.split(r"[\s,，;；]+", cleaned.strip())
    seen = set()
    result: List[str] = []
    for tok in raw_tokens:
        if not tok:
            continue
        # 清理层级标签内部空段
        if "::" in tok:
            tok = "::".join(p for p in tok.split("::") if p)
        if tok and tok not in seen:
            seen.add(tok)
            result.append(tok)
    return " ".join(result)


def merge_tags(existing_tags: str, added_tags: str) -> str:
    """在原有标签基础上追加新标签（自动去重）。"""
    return normalize_tags(f"{existing_tags} {added_tags}")


# ============================ LaTeX -> MathJax 核心清洗 ============================

def _sanitize_math_body(expr: str, options: ConversionOptions) -> str:
    """清理单个公式内部可能与 Anki 冲突的语法。"""
    body = expr.strip("\r")

    if options.escape_lt_gt:
        # 保留 \left< / \right> 等命令组合，仅替换比较运算符 < 和 >
        body = re.sub(r"(?<!\\left)<(?=[a-zA-Z0-9])", r"\\lt ", body)
        body = re.sub(r"(?<!\\left)<", r"\\lt", body)
        body = re.sub(r"(?<!\\right)>(?=[a-zA-Z0-9])", r"\\gt ", body)
        body = re.sub(r"(?<!\\right)>", r"\\gt", body)

    if options.cloze_safe_braces:
        while "}}" in body:
            body = body.replace("}}", "} }")

    return body


def convert_text(text: str, options: ConversionOptions) -> Tuple[str, int, List[str]]:
    """
    将文本中的 LaTeX 公式转换为 Anki MathJax 格式。
    返回: (转换后的文本, 转换公式数, 警告列表)
    """
    warnings: List[str] = []
    converted_count = 0
    placeholders: List[str] = []

    def stash(replacement: str) -> str:
        nonlocal converted_count
        converted_count += 1
        token = f"\x00MJX_{len(placeholders)}\x00"
        placeholders.append(replacement)
        return token

    # 0. 先保护已有的 \( ... \) 和 \[ ... \]（若开启选项则同样清理内部 < > / }}）
    text = re.sub(
        r"\\\((.+?)\\\)",
        lambda m: stash(r"\(" + _sanitize_math_body(m.group(1), options) + r"\)"),
        text,
        flags=re.S,
    )
    text = re.sub(
        r"\\\[(.+?)\\\]",
        lambda m: stash(r"\[" + _sanitize_math_body(m.group(1), options) + r"\]"),
        text,
        flags=re.S,
    )

    # 1. 可选：转换旧版 Anki [$$]...[/$$]、[$]...[/$]、[latex]...[/latex]
    if options.convert_legacy_tags:
        text = re.sub(
            r"\[\$\$\](.+?)\[/\$\$\]",
            lambda m: stash(r"\[" + _sanitize_math_body(m.group(1), options) + r"\]"),
            text,
            flags=re.S | re.I,
        )
        text = re.sub(
            r"\[\$\](.+?)\[/\$\]",
            lambda m: stash(r"\(" + _sanitize_math_body(m.group(1), options) + r"\)"),
            text,
            flags=re.S | re.I,
        )
        text = re.sub(
            r"\[latex\](.+?)\[/latex\]",
            lambda m: stash(r"\(" + _sanitize_math_body(m.group(1), options) + r"\)"),
            text,
            flags=re.S | re.I,
        )

    # 2. 转换块级公式 $$...$$ -> \[...\]
    text = re.sub(
        r"(?<!\\)\$\$(.+?)(?<!\\)\$\$",
        lambda m: stash(r"\[" + _sanitize_math_body(m.group(1), options) + r"\]"),
        text,
        flags=re.S,
    )

    # 3. 转换行内公式 $...$ -> \(...\)
    text = re.sub(
        r"(?<!\\)\$(?!\$)(.+?)(?<!\\)\$(?!\$)",
        lambda m: stash(r"\(" + _sanitize_math_body(m.group(1), options) + r"\)"),
        text,
        flags=re.S,
    )

    # 检查是否存在未配对的 $
    if re.search(r"(?<!\\)\$", text):
        warnings.append("检测到未配对的 '$' 符号（可能为货币符号或遗漏闭合符号）")

    # 还原占位符
    for idx, val in enumerate(placeholders):
        text = text.replace(f"\x00MJX_{idx}\x00", val)

    # 可选：将换行转为 <br>
    if options.newline_to_br:
        text = text.replace("\r\n", "\n").replace("\r", "\n").replace("\n", "<br>")

    return text, converted_count, warnings


# ============================ CSV 读取、文件头生成与写出 ============================

def read_csv_auto_encoding(path: Path) -> Tuple[Dict[str, str], List[List[str]]]:
    """
    自动尝试 UTF-8-SIG / UTF-8 / GB18030 读取 CSV。
    同时自动识别并剥离文件顶部已有的 Anki 2.1.54+ '#key:value' 文件头指令，避免被当作卡片行重复处理。
    返回: (解析到的旧文件头字典, 纯数据行列表)
    """
    last_err: Optional[Exception] = None
    raw_rows: Optional[List[List[str]]] = None

    for enc in ("utf-8-sig", "utf-8", "gb18030"):
        try:
            with path.open("r", encoding=enc, newline="") as f:
                raw_rows = list(csv.reader(f))
            break
        except UnicodeDecodeError as e:
            last_err = e

    if raw_rows is None:
        raise UnicodeDecodeError(
            "unknown", b"", 0, 1, f"无法识别文件编码（已尝试 utf-8-sig / utf-8 / gb18030）: {last_err}"
        )

    existing_headers: Dict[str, str] = {}
    data_start_idx = 0
    for idx, row in enumerate(raw_rows):
        if not row or not any(c.strip() for c in row):
            data_start_idx = idx + 1
            continue
        if len(row) == 1:
            m = ANKI_HEADER_RE.match(row[0].strip())
            if m:
                key = m.group(1).strip().lower()
                val = m.group(2).strip()
                existing_headers[key] = val
                data_start_idx = idx + 1
                continue
        break

    # 若原文件已带 #deck column / #tags column，剥离旧的元信息列，只保留纯内容列以便重新绑定牌组与标签
    meta_cols_0based = set()
    for col_key in ("deck column", "tags column"):
        if col_key in existing_headers and existing_headers[col_key].isdigit():
            col_idx = int(existing_headers[col_key]) - 1
            if col_idx >= 0:
                meta_cols_0based.add(col_idx)

    data_rows: List[List[str]] = []
    for row in raw_rows[data_start_idx:]:
        if not row or not any(c.strip() for c in row):
            continue
        if meta_cols_0based:
            filtered = [cell for i, cell in enumerate(row) if i not in meta_cols_0based]
            data_rows.append(filtered)
        else:
            data_rows.append(row)

    return existing_headers, data_rows


def build_anki_headers(
    options: ConversionOptions,
    deck_col_1based: Optional[int] = None,
    tags_col_1based: Optional[int] = None,
    fixed_deck: Optional[str] = None,
    fixed_tags: Optional[str] = None,
) -> List[str]:
    """生成符合 Anki 2.1.54+ 规范的文件头注释指令列表。"""
    headers = [
        "#separator:comma",
        f"#html:{'true' if options.newline_to_br else 'false'}",
    ]
    notetype = options.notetype.strip()
    if notetype:
        headers.append(f"#notetype:{notetype}")
    if fixed_deck:
        headers.append(f"#deck:{fixed_deck}")
    elif deck_col_1based is not None:
        headers.append(f"#deck column:{deck_col_1based}")

    if fixed_tags:
        headers.append(f"#tags:{fixed_tags}")
    elif tags_col_1based is not None:
        headers.append(f"#tags column:{tags_col_1based}")

    return headers


def clean_entry_rows(entry: FileEntry, options: ConversionOptions) -> FileResult:
    """读取并清洗单个 FileEntry 的所有数据行（暂不写盘，供独立导出或合并导出复用）。"""
    warnings: List[str] = []
    try:
        _, rows = read_csv_auto_encoding(entry.src_path)
        cleaned_rows: List[List[str]] = []
        formula_total = 0

        for r_idx, row in enumerate(rows, 1):
            new_row: List[str] = []
            for c_idx, cell in enumerate(row, 1):
                new_cell, count, cell_warns = convert_text(cell, options)
                formula_total += count
                for w in cell_warns:
                    warnings.append(f"第 {r_idx} 行第 {c_idx} 列: {w}")
                new_row.append(new_cell)
            cleaned_rows.append(new_row)

        return FileResult(
            src_path=entry.src_path,
            out_path=None,
            deck=entry.deck,
            tags=entry.tags,
            row_count=len(cleaned_rows),
            formula_count=formula_total,
            cleaned_rows=cleaned_rows,
            warnings=warnings,
        )
    except Exception as exc:
        return FileResult(
            src_path=entry.src_path,
            out_path=None,
            deck=entry.deck,
            tags=entry.tags,
            row_count=0,
            formula_count=0,
            cleaned_rows=[],
            warnings=warnings,
            error=str(exc),
        )


def convert_csv_file(
    src_path: Path,
    out_dir: Path,
    options: ConversionOptions,
    deck: str = "",
    tags: str = "",
) -> FileResult:
    """独立导出模式：清洗单个 CSV 并写出到输出目录。"""
    entry = FileEntry(src_path=src_path, deck=deck, tags=tags)
    res = clean_entry_rows(entry, options)
    if res.error:
        return res

    out_dir.mkdir(parents=True, exist_ok=True)
    out_path = out_dir / src_path.name
    res.out_path = out_path

    # 注意：写入 Anki '#' 文件头时必须使用无 BOM 的纯 UTF-8，否则首行 BOM 会影响部分 Anki 版本识别 #separator
    use_bom = options.output_utf8_bom and not options.write_anki_headers
    out_enc = "utf-8-sig" if use_bom else "utf-8"

    try:
        with out_path.open("w", encoding=out_enc, newline="") as f:
            if options.write_anki_headers:
                headers = build_anki_headers(
                    options,
                    fixed_deck=entry.deck,
                    fixed_tags=entry.tags if entry.tags else None,
                )
                for h in headers:
                    f.write(h + "\r\n")
            writer = csv.writer(f)
            writer.writerows(res.cleaned_rows)
    except Exception as exc:
        res.error = str(exc)

    return res


def merge_csv_entries(
    entries: List[FileEntry],
    out_file: Path,
    options: ConversionOptions,
) -> MergeResult:
    """
    合并导出模式：清洗多个 FileEntry，统一对齐内容列后附加 Deck 列与 Tags 列，
    并在文件顶部写入 Anki 2.1.54+ 文件头注释指令（#separator / #html / #deck column / #tags column）。
    """
    file_results: List[FileResult] = []
    max_cols = 2

    for entry in entries:
        res = clean_entry_rows(entry, options)
        file_results.append(res)
        if not res.error:
            for r in res.cleaned_rows:
                if len(r) > max_cols:
                    max_cols = len(r)

    deck_col_1based = max_cols + 1
    tags_col_1based = max_cols + 2
    headers = build_anki_headers(
        options,
        deck_col_1based=deck_col_1based,
        tags_col_1based=tags_col_1based,
    )

    out_file.parent.mkdir(parents=True, exist_ok=True)

    total_rows = 0
    total_formulas = 0

    # 带 Anki 文件头的合并文件强制使用无 BOM 的纯 UTF-8，确保 Anki 100% 识别第一行 #separator:comma
    with out_file.open("w", encoding="utf-8", newline="") as f:
        for h in headers:
            f.write(h + "\r\n")
        writer = csv.writer(f)
        for res in file_results:
            if res.error:
                continue
            res.out_path = out_file
            total_rows += res.row_count
            total_formulas += res.formula_count
            for row in res.cleaned_rows:
                padded = list(row) + [""] * (max_cols - len(row))
                padded.append(res.deck)
                padded.append(res.tags)
                writer.writerow(padded)

    return MergeResult(
        out_path=out_file,
        file_results=file_results,
        total_rows=total_rows,
        total_formulas=total_formulas,
        deck_column=deck_col_1based,
        tags_column=tags_col_1based,
        headers_written=headers,
    )


def collect_csv_files(
    folder: Path,
    recursive: bool = False,
    exclude_dir_name: str = DEFAULT_OUTPUT_SUBDIR,
) -> List[Path]:
    """从文件夹收集 CSV 文件，自动排除默认输出目录与合并输出文件以避免重复转换。"""
    results: List[Path] = []
    if recursive:
        for root, dirs, files in os.walk(folder):
            dirs[:] = [d for d in dirs if d != exclude_dir_name]
            for name in sorted(files):
                if name.lower().endswith(".csv") and name != DEFAULT_MERGED_FILENAME:
                    results.append(Path(root) / name)
    else:
        for item in sorted(folder.iterdir()):
            if (
                item.is_file()
                and item.suffix.lower() == ".csv"
                and item.name != DEFAULT_MERGED_FILENAME
            ):
                results.append(item)
    return results


# ============================ GUI 图形界面 ============================

def launch_gui() -> None:
    # 开启 Windows 高分屏 DPI 感知，避免打包为 EXE 后在缩放屏幕上字体发虚
    if sys.platform == "win32":
        try:
            import ctypes
            ctypes.windll.shcore.SetProcessDpiAwareness(1)
        except Exception:
            pass

    import tkinter as tk
    from tkinter import filedialog, messagebox, simpledialog, ttk

    root = tk.Tk()
    root.title("Anki 闪卡 LaTeX → MathJax 清洗与多牌组合并工具 (Anki 2.1.54+)")
    root.geometry("1040x740")
    root.minsize(900, 650)

    style = ttk.Style()
    if "vista" in style.theme_names():
        style.theme_use("vista")
    style.configure("Treeview", rowheight=26)

    entries: List[FileEntry] = []
    source_folder: Optional[Path] = None
    last_output_target: Optional[Path] = None
    inline_editor: Optional[tk.Widget] = None

    # 状态变量
    var_recursive = tk.BooleanVar(value=False)
    var_mode = tk.StringVar(value="merge")  # "merge" 或 "separate"
    var_merged_name = tk.StringVar(value=DEFAULT_MERGED_FILENAME)
    var_separate_headers = tk.BooleanVar(value=True)
    var_notetype = tk.StringVar(value="")

    var_parent_deck = tk.StringVar(value="")
    var_full_deck = tk.StringVar(value="")
    var_tags_input = tk.StringVar(value="")

    var_custom_out = tk.StringVar(value="")
    var_escape_lt_gt = tk.BooleanVar(value=True)
    var_legacy_tags = tk.BooleanVar(value=True)
    var_cloze_safe = tk.BooleanVar(value=False)
    var_newline_br = tk.BooleanVar(value=False)

    main_frame = ttk.Frame(root, padding=12)
    main_frame.pack(fill=tk.BOTH, expand=True)

    # -------------------- 1. 文件导入与牌组/子牌组/标签编辑区 --------------------
    top_frame = ttk.LabelFrame(
        main_frame,
        text="1. 导入 CSV 文件并配置牌组 / 子牌组（使用 :: 分隔层级）与标签（双击单元格可直接编辑）",
        padding=10,
    )
    top_frame.pack(fill=tk.BOTH, expand=True, pady=(0, 8))

    # 顶部按钮栏
    import_bar = ttk.Frame(top_frame)
    import_bar.pack(fill=tk.X, pady=(0, 6))

    # 中部左右分栏：左侧文件表格，右侧牌组层级树预览
    paned = ttk.PanedWindow(top_frame, orient=tk.HORIZONTAL)
    paned.pack(fill=tk.BOTH, expand=True, pady=(0, 6))

    # 左侧表格
    table_container = ttk.Frame(paned)
    paned.add(table_container, weight=3)

    columns = ("filename", "deck", "tags", "folder")
    tree = ttk.Treeview(table_container, columns=columns, show="headings", selectmode="extended", height=9)
    tree.heading("filename", text="CSV 文件名")
    tree.heading("deck", text="所属牌组（支持 父牌组::子牌组，双击编辑）")
    tree.heading("tags", text="标签（空格分隔，双击编辑）")
    tree.heading("folder", text="所在目录")

    tree.column("filename", width=210, minwidth=140)
    tree.column("deck", width=260, minwidth=180)
    tree.column("tags", width=150, minwidth=100)
    tree.column("folder", width=140, minwidth=100)

    tree_scroll_y = ttk.Scrollbar(table_container, orient=tk.VERTICAL, command=tree.yview)
    tree.configure(yscrollcommand=tree_scroll_y.set)
    tree.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
    tree_scroll_y.pack(side=tk.RIGHT, fill=tk.Y)

    # 右侧实时牌组层级树
    deck_tree_frame = ttk.Frame(paned)
    paned.add(deck_tree_frame, weight=1)

    deck_tree_header = ttk.Frame(deck_tree_frame)
    deck_tree_header.pack(fill=tk.X, pady=(0, 4))
    ttk.Label(deck_tree_header, text="牌组父子层级预览：").pack(side=tk.LEFT)

    deck_tree = ttk.Treeview(deck_tree_frame, show="tree", selectmode="browse", height=8)
    deck_tree_scroll = ttk.Scrollbar(deck_tree_frame, orient=tk.VERTICAL, command=deck_tree.yview)
    deck_tree.configure(yscrollcommand=deck_tree_scroll.set)

    deck_node_fullpath: Dict[str, str] = {}

    def refresh_deck_hierarchy_tree() -> None:
        deck_tree.delete(*deck_tree.get_children())
        deck_node_fullpath.clear()
        node_map: Dict[str, str] = {}
        deck_counts: Dict[str, int] = {}

        for e in entries:
            parts = e.deck.split("::")
            for i in range(1, len(parts) + 1):
                prefix = "::".join(parts[:i])
                deck_counts[prefix] = deck_counts.get(prefix, 0) + 1

        for e in entries:
            parts = e.deck.split("::")
            parent_iid = ""
            for i, part in enumerate(parts, 1):
                prefix = "::".join(parts[:i])
                if prefix not in node_map:
                    cnt = deck_counts[prefix]
                    iid = deck_tree.insert(
                        parent_iid,
                        tk.END,
                        text=f"{part} ({cnt})",
                        open=True,
                    )
                    node_map[prefix] = iid
                    deck_node_fullpath[iid] = prefix
                parent_iid = node_map[prefix]

    def refresh_table(preserve_indices: Optional[List[int]] = None) -> None:
        nonlocal inline_editor
        if inline_editor is not None:
            inline_editor.destroy()
            inline_editor = None

        tree.delete(*tree.get_children())
        for idx, e in enumerate(entries):
            iid = str(idx)
            tree.insert(
                "",
                tk.END,
                iid=iid,
                values=(e.src_path.name, e.deck, e.tags, str(e.src_path.parent)),
            )
        if preserve_indices:
            valid_iids = [str(i) for i in preserve_indices if 0 <= i < len(entries)]
            if valid_iids:
                tree.selection_set(valid_iids)
        lbl_count.config(text=f"共 {len(entries)} 个文件（若不修改牌组，默认使用各自文件名作为牌组名）")
        refresh_deck_hierarchy_tree()

    def get_selected_indices(require_selection: bool = True) -> List[int]:
        sel = [int(iid) for iid in tree.selection()]
        if not sel and require_selection:
            messagebox.showinfo("提示", "请先在表格中选择要修改的文件行（可按 Ctrl/Shift 多选，或点击“全选”）。")
        return sel

    # 点击右侧牌组层级节点时，自动在左侧高亮选中该牌组（含子牌组）下的所有文件
    def on_deck_tree_select(_event: object) -> None:
        sel = deck_tree.selection()
        if not sel:
            return
        prefix = deck_node_fullpath.get(sel[0], "")
        if not prefix:
            return
        matching_iids = [
            str(idx)
            for idx, e in enumerate(entries)
            if e.deck == prefix or e.deck.startswith(prefix + "::")
        ]
        tree.selection_set(matching_iids)
        if matching_iids:
            tree.see(matching_iids[0])

    deck_tree.bind("<<TreeviewSelect>>", on_deck_tree_select)

    def on_rename_deck_node() -> None:
        sel = deck_tree.selection()
        if not sel:
            messagebox.showinfo("提示", "请先在右侧“牌组父子层级预览”中点击要重命名的父牌组或子牌组节点。")
            return
        old_prefix = deck_node_fullpath.get(sel[0], "")
        if not old_prefix:
            return
        new_prefix = simpledialog.askstring(
            "重命名牌组 / 子牌组节点",
            f"将牌组节点「{old_prefix}」（及其下所有子牌组）重命名为：\n（可使用 :: 调整父子层级，例如 期末复习::{old_prefix}）",
            initialvalue=old_prefix,
            parent=root,
        )
        if new_prefix is None:
            return
        norm_new = normalize_deck_name(new_prefix)
        if not norm_new:
            messagebox.showwarning("无效牌组名", "牌组名称不能为空。")
            return
        changed = []
        for idx, e in enumerate(entries):
            updated = rename_deck_prefix(e.deck, old_prefix, norm_new)
            if updated != e.deck:
                e.deck = updated
                changed.append(idx)
        refresh_table(preserve_indices=changed)

    ttk.Button(deck_tree_header, text="重命名节点...", command=on_rename_deck_node).pack(side=tk.RIGHT)
    deck_tree.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
    deck_tree_scroll.pack(side=tk.RIGHT, fill=tk.Y)

    # 双击表格单元格直接内联编辑（支持 Enter 保存、Tab 切换牌组/标签列、Esc 取消）
    def start_inline_edit(row_iid: str, col_id: str) -> None:
        nonlocal inline_editor
        if col_id not in ("#2", "#3"):  # #2=deck, #3=tags
            return
        if inline_editor is not None:
            inline_editor.destroy()
            inline_editor = None

        bbox = tree.bbox(row_iid, col_id)
        if not bbox:
            return
        x, y, width, height = bbox
        idx = int(row_iid)
        entry_obj = entries[idx]
        init_val = entry_obj.deck if col_id == "#2" else entry_obj.tags

        edit_var = tk.StringVar(value=init_val)
        editor = ttk.Entry(tree, textvariable=edit_var)
        editor.place(x=x, y=y, width=width, height=height)
        editor.focus_set()
        editor.selection_range(0, tk.END)
        inline_editor = editor

        committed = False

        def commit(next_action: Optional[str] = None) -> None:
            nonlocal inline_editor, committed
            if committed:
                return
            committed = True
            raw_val = edit_var.get()
            if col_id == "#2":
                entry_obj.deck = normalize_deck_name(raw_val, fallback=entry_obj.src_path.stem)
            else:
                entry_obj.tags = normalize_tags(raw_val)

            if inline_editor is not None:
                inline_editor.destroy()
                inline_editor = None

            refresh_table(preserve_indices=[idx])

            if next_action == "tab":
                next_col = "#3" if col_id == "#2" else "#2"
                next_idx = idx if col_id == "#2" else (idx + 1 if idx + 1 < len(entries) else idx)
                tree.see(str(next_idx))
                root.after(20, lambda: start_inline_edit(str(next_idx), next_col))
            elif next_action == "down":
                if idx + 1 < len(entries):
                    tree.see(str(idx + 1))
                    root.after(20, lambda: start_inline_edit(str(idx + 1), col_id))

        def cancel(_event: object = None) -> None:
            nonlocal inline_editor, committed
            committed = True
            if inline_editor is not None:
                inline_editor.destroy()
                inline_editor = None

        editor.bind("<Return>", lambda _e: commit("down"))
        editor.bind("<Tab>", lambda _e: (commit("tab"), "break")[1])
        editor.bind("<Escape>", cancel)
        editor.bind("<FocusOut>", lambda _e: commit(None))

    def on_tree_double_click(event: tk.Event) -> None:  # type: ignore[type-arg]
        region = tree.identify("region", event.x, event.y)
        if region != "cell":
            return
        row_iid = tree.identify_row(event.y)
        col_id = tree.identify_column(event.x)
        if row_iid and col_id in ("#2", "#3"):
            start_inline_edit(row_iid, col_id)

    tree.bind("<Double-1>", on_tree_double_click)

    # 选中单行时自动将当前行的牌组与标签同步到下方快捷输入框，方便微调
    def on_tree_select(_event: object) -> None:
        sel = [int(iid) for iid in tree.selection()]
        if len(sel) == 1:
            e = entries[sel[0]]
            var_full_deck.set(e.deck)
            var_tags_input.set(e.tags)

    tree.bind("<<TreeviewSelect>>", on_tree_select)

    # 导入操作函数
    def add_files(file_paths: List[Path], base_folder: Optional[Path] = None) -> None:
        existing = {e.src_path.resolve() for e in entries}
        for p in file_paths:
            rp = p.resolve()
            if rp in existing:
                continue
            # 若递归导入了子文件夹，自动把相对子目录作为父牌组，文件名为子牌组；同级目录则直接用文件名
            if base_folder is not None:
                rel_parent = p.parent.relative_to(base_folder)
                if rel_parent.parts:
                    default_deck = "::".join(list(rel_parent.parts) + [p.stem])
                else:
                    default_deck = p.stem
            else:
                default_deck = p.stem
            entries.append(FileEntry(src_path=p, deck=default_deck))
            existing.add(rp)
        refresh_table()

    def on_pick_files() -> None:
        nonlocal source_folder
        paths = filedialog.askopenfilenames(
            title="选择 Anki 闪卡 CSV 文件",
            filetypes=[("CSV 文件", "*.csv"), ("所有文件", "*.*")],
        )
        if not paths:
            return
        source_folder = None
        add_files([Path(p) for p in paths])

    def on_pick_folder() -> None:
        nonlocal source_folder
        folder = filedialog.askdirectory(title="选择包含 CSV 闪卡的文件夹")
        if not folder:
            return
        source_folder = Path(folder)
        entries.clear()
        found = collect_csv_files(source_folder, recursive=var_recursive.get())
        add_files(found, base_folder=source_folder)
        if not found:
            messagebox.showinfo("提示", "该文件夹中未找到任何 CSV 文件。")

    def on_toggle_recursive() -> None:
        if source_folder is not None:
            entries.clear()
            found = collect_csv_files(source_folder, recursive=var_recursive.get())
            add_files(found, base_folder=source_folder)

    def on_remove_selected() -> None:
        sel = set(int(iid) for iid in tree.selection())
        if not sel:
            return
        entries[:] = [e for idx, e in enumerate(entries) if idx not in sel]
        refresh_table()

    def on_clear_all() -> None:
        nonlocal source_folder
        entries.clear()
        source_folder = None
        refresh_table()

    ttk.Button(import_bar, text="导入 CSV 文件...", command=on_pick_files).pack(side=tk.LEFT, padx=(0, 6))
    ttk.Button(import_bar, text="导入文件夹...", command=on_pick_folder).pack(side=tk.LEFT, padx=(0, 6))
    ttk.Checkbutton(
        import_bar, text="包含子文件夹（自动以子目录为父牌组）", variable=var_recursive, command=on_toggle_recursive
    ).pack(side=tk.LEFT, padx=(4, 12))

    lbl_count = ttk.Label(import_bar, text="共 0 个文件", foreground="#555555")
    lbl_count.pack(side=tk.LEFT)

    ttk.Button(import_bar, text="清空列表", command=on_clear_all).pack(side=tk.RIGHT)
    ttk.Button(import_bar, text="移除选中", command=on_remove_selected).pack(side=tk.RIGHT, padx=(0, 6))

    # 牌组/子牌组与标签批量快捷编辑栏
    edit_bar = ttk.Frame(top_frame)
    edit_bar.pack(fill=tk.X)

    # 第一行：牌组与子牌组编辑
    deck_edit_row = ttk.Frame(edit_bar)
    deck_edit_row.pack(fill=tk.X, pady=2)

    def on_select_all() -> None:
        tree.selection_set([str(i) for i in range(len(entries))])

    def on_add_parent_deck() -> None:
        sel = get_selected_indices()
        if not sel:
            return
        parent = normalize_deck_name(var_parent_deck.get())
        if not parent:
            messagebox.showwarning("提示", "请先输入父牌组名称（支持多级如 期末::大学物理）。")
            return
        for idx in sel:
            entries[idx].deck = prepend_parent_deck(entries[idx].deck, parent)
        refresh_table(preserve_indices=sel)

    def on_strip_parent_deck() -> None:
        sel = get_selected_indices()
        if not sel:
            return
        for idx in sel:
            entries[idx].deck = strip_top_parent_deck(entries[idx].deck)
        refresh_table(preserve_indices=sel)

    def on_set_exact_deck() -> None:
        sel = get_selected_indices()
        if not sel:
            return
        target = normalize_deck_name(var_full_deck.get())
        if not target:
            messagebox.showwarning("提示", "请输入要设置的牌组名（子牌组用 :: 分隔，如 概率论::第一章）。")
            return
        for idx in sel:
            entries[idx].deck = target
        refresh_table(preserve_indices=sel)

    def on_reset_deck_to_filename() -> None:
        sel = get_selected_indices()
        if not sel:
            return
        for idx in sel:
            entries[idx].deck = normalize_deck_name(entries[idx].src_path.stem) or entries[idx].src_path.stem
        refresh_table(preserve_indices=sel)

    ttk.Button(deck_edit_row, text="全选", width=6, command=on_select_all).pack(side=tk.LEFT, padx=(0, 8))
    ttk.Label(deck_edit_row, text="父牌组:").pack(side=tk.LEFT)
    ttk.Entry(deck_edit_row, textvariable=var_parent_deck, width=16).pack(side=tk.LEFT, padx=(4, 4))
    ttk.Button(deck_edit_row, text="添加父牌组 (前缀::)", command=on_add_parent_deck).pack(side=tk.LEFT, padx=(0, 4))
    ttk.Button(deck_edit_row, text="剥离顶层父牌组", command=on_strip_parent_deck).pack(side=tk.LEFT, padx=(0, 12))

    ttk.Label(deck_edit_row, text="完整牌组:").pack(side=tk.LEFT)
    ttk.Entry(deck_edit_row, textvariable=var_full_deck, width=22).pack(side=tk.LEFT, padx=(4, 4))
    ttk.Button(deck_edit_row, text="设为所选牌组", command=on_set_exact_deck).pack(side=tk.LEFT, padx=(0, 4))
    ttk.Button(deck_edit_row, text="重置为文件名", command=on_reset_deck_to_filename).pack(side=tk.LEFT)

    # 第二行：标签快捷编辑
    tag_edit_row = ttk.Frame(edit_bar)
    tag_edit_row.pack(fill=tk.X, pady=(4, 0))

    def on_append_tags() -> None:
        sel = get_selected_indices()
        if not sel:
            return
        added = normalize_tags(var_tags_input.get())
        if not added:
            messagebox.showwarning("提示", "请先输入要追加的标签（多个标签用空格或逗号分隔）。")
            return
        for idx in sel:
            entries[idx].tags = merge_tags(entries[idx].tags, added)
        refresh_table(preserve_indices=sel)

    def on_set_tags() -> None:
        sel = get_selected_indices()
        if not sel:
            return
        new_tags = normalize_tags(var_tags_input.get())
        for idx in sel:
            entries[idx].tags = new_tags
        refresh_table(preserve_indices=sel)

    def on_clear_tags() -> None:
        sel = get_selected_indices()
        if not sel:
            return
        for idx in sel:
            entries[idx].tags = ""
        refresh_table(preserve_indices=sel)

    ttk.Label(tag_edit_row, text="标签编辑（空格/逗号分隔，支持 科目::章节 层级标签）:").pack(side=tk.LEFT)
    ttk.Entry(tag_edit_row, textvariable=var_tags_input, width=28).pack(side=tk.LEFT, padx=(6, 6))
    ttk.Button(tag_edit_row, text="追加到所选", command=on_append_tags).pack(side=tk.LEFT, padx=(0, 4))
    ttk.Button(tag_edit_row, text="覆盖所选标签", command=on_set_tags).pack(side=tk.LEFT, padx=(0, 4))
    ttk.Button(tag_edit_row, text="清空所选标签", command=on_clear_tags).pack(side=tk.LEFT)

    # -------------------- 2. 合并设置与 Anki 2.1.54+ 文件头配置 --------------------
    mode_frame = ttk.LabelFrame(main_frame, text="2. 合并模式与 Anki 2.1.54+ 文件头指令配置", padding=10)
    mode_frame.pack(fill=tk.X, pady=(0, 8))

    mode_row1 = ttk.Frame(mode_frame)
    mode_row1.pack(fill=tk.X, pady=2)

    def update_mode_ui() -> None:
        is_merge = var_mode.get() == "merge"
        entry_merged_name.config(state=tk.NORMAL if is_merge else tk.DISABLED)
        chk_sep_headers.config(state=tk.DISABLED if is_merge else tk.NORMAL)

    ttk.Radiobutton(
        mode_row1,
        text="合并为一个 CSV 文件（自动写入 #separator / #html / #deck column / #tags column 文件头）",
        variable=var_mode,
        value="merge",
        command=update_mode_ui,
    ).pack(side=tk.LEFT)

    ttk.Label(mode_row1, text="  合并文件名:").pack(side=tk.LEFT)
    entry_merged_name = ttk.Entry(mode_row1, textvariable=var_merged_name, width=26)
    entry_merged_name.pack(side=tk.LEFT, padx=(4, 0))

    mode_row2 = ttk.Frame(mode_frame)
    mode_row2.pack(fill=tk.X, pady=(4, 0))

    ttk.Radiobutton(
        mode_row2,
        text="分别导出为独立 CSV 文件",
        variable=var_mode,
        value="separate",
        command=update_mode_ui,
    ).pack(side=tk.LEFT, padx=(0, 14))

    chk_sep_headers = ttk.Checkbutton(
        mode_row2,
        text="独立文件也写入 #deck 与 #tags 文件头指令",
        variable=var_separate_headers,
        state=tk.DISABLED,
    )
    chk_sep_headers.pack(side=tk.LEFT, padx=(0, 20))

    ttk.Label(mode_row2, text="可选笔记类型 (#notetype，留空则在 Anki 中自选):").pack(side=tk.LEFT)
    ttk.Entry(mode_row2, textvariable=var_notetype, width=16).pack(side=tk.LEFT, padx=(4, 0))

    # -------------------- 3. LaTeX 清洗选项与输出目录 --------------------
    opt_out_frame = ttk.LabelFrame(main_frame, text="3. LaTeX 清洗选项与输出目录", padding=10)
    opt_out_frame.pack(fill=tk.X, pady=(0, 8))

    opt_grid = ttk.Frame(opt_out_frame)
    opt_grid.pack(fill=tk.X, pady=(0, 6))

    ttk.Checkbutton(
        opt_grid,
        text="公式内 < > 转为 \\lt \\gt（推荐，防止 Anki HTML 误解析）",
        variable=var_escape_lt_gt,
    ).grid(row=0, column=0, sticky=tk.W, padx=(0, 18), pady=1)

    ttk.Checkbutton(
        opt_grid,
        text="兼容旧版 [latex] / [$] / [$$] 标签",
        variable=var_legacy_tags,
    ).grid(row=0, column=1, sticky=tk.W, pady=1)

    ttk.Checkbutton(
        opt_grid,
        text="Cloze 填空安全（公式内 }} 拆为 } }）",
        variable=var_cloze_safe,
    ).grid(row=1, column=0, sticky=tk.W, padx=(0, 18), pady=1)

    ttk.Checkbutton(
        opt_grid,
        text="HTML 模式：单元格换行转 <br>（写入 #html:true；不勾选则写 #html:false 由 Anki 自动保留换行）",
        variable=var_newline_br,
    ).grid(row=1, column=1, sticky=tk.W, pady=1)

    out_row = ttk.Frame(opt_out_frame)
    out_row.pack(fill=tk.X)
    ttk.Label(out_row, text="输出目录（留空默认在源同目录生成 Anki_MathJax闪卡）:").pack(side=tk.LEFT)
    ttk.Entry(out_row, textvariable=var_custom_out).pack(side=tk.LEFT, fill=tk.X, expand=True, padx=(6, 6))

    def on_pick_out_dir() -> None:
        folder = filedialog.askdirectory(title="选择输出文件夹")
        if folder:
            var_custom_out.set(folder)

    ttk.Button(out_row, text="浏览...", command=on_pick_out_dir).pack(side=tk.LEFT, padx=(0, 4))
    ttk.Button(out_row, text="恢复默认", command=lambda: var_custom_out.set("")).pack(side=tk.LEFT)

    # -------------------- 4. 执行与日志 --------------------
    action_row = ttk.Frame(main_frame)
    action_row.pack(fill=tk.X, pady=(0, 6))

    def append_log(msg: str) -> None:
        log_text.config(state=tk.NORMAL)
        log_text.insert(tk.END, msg + "\n")
        log_text.see(tk.END)
        log_text.config(state=tk.DISABLED)

    def on_open_output() -> None:
        if last_output_target and last_output_target.exists():
            folder = last_output_target if last_output_target.is_dir() else last_output_target.parent
            os.startfile(str(folder))
        else:
            messagebox.showinfo("提示", "尚未生成输出文件。")

    def resolve_base_output_dir() -> Path:
        custom = var_custom_out.get().strip()
        if custom:
            return Path(custom)
        if source_folder is not None:
            return source_folder / DEFAULT_OUTPUT_SUBDIR
        return entries[0].src_path.parent / DEFAULT_OUTPUT_SUBDIR

    def on_run() -> None:
        nonlocal last_output_target
        if not entries:
            messagebox.showwarning("未选择文件", "请先导入至少一个 CSV 文件或文件夹。")
            return

        is_merge = var_mode.get() == "merge"
        options = ConversionOptions(
            escape_lt_gt=var_escape_lt_gt.get(),
            convert_legacy_tags=var_legacy_tags.get(),
            cloze_safe_braces=var_cloze_safe.get(),
            newline_to_br=var_newline_br.get(),
            write_anki_headers=True if is_merge else var_separate_headers.get(),
            notetype=var_notetype.get().strip(),
        )

        log_text.config(state=tk.NORMAL)
        log_text.delete("1.0", tk.END)
        log_text.config(state=tk.DISABLED)

        base_out_dir = resolve_base_output_dir()

        if is_merge:
            merged_name = var_merged_name.get().strip() or DEFAULT_MERGED_FILENAME
            if not merged_name.lower().endswith(".csv"):
                merged_name += ".csv"
            out_file = base_out_dir / merged_name

            merge_res = merge_csv_entries(entries, out_file, options)
            last_output_target = out_file

            append_log("已写入 Anki 2.1.54+ 文件头指令：")
            for h in merge_res.headers_written:
                append_log(f"  {h}")
            append_log("-" * 65)

            ok_files, err_count, warn_count = 0, 0, 0
            for res in merge_res.file_results:
                if res.error:
                    err_count += 1
                    append_log(f"[失败] {res.src_path.name} -> {res.error}")
                else:
                    ok_files += 1
                    tag_info = f" | 标签: {res.tags}" if res.tags else ""
                    append_log(
                        f"[已合并] {res.src_path.name} → 牌组「{res.deck}」{tag_info} "
                        f"({res.row_count} 张闪卡, {res.formula_count} 处公式)"
                    )
                    for w in res.warnings:
                        warn_count += 1
                        append_log(f"   ⚠ {w}")

            append_log("-" * 65)
            append_log(
                f"合并完成！成功合并 {ok_files} 个文件（失败 {err_count} 个），"
                f"总计 {merge_res.total_rows} 张闪卡、{merge_res.total_formulas} 处公式，警告 {warn_count} 条。"
            )
            append_log(f"合并文件路径：{out_file}")
            btn_open_out.config(state=tk.NORMAL)

            messagebox.showinfo(
                "合并与清洗完成",
                f"已将 {ok_files} 个文件合并为单个 Anki CSV！\n"
                f"共 {merge_res.total_rows} 张闪卡，{merge_res.total_formulas} 处公式。\n\n"
                f"输出文件：\n{out_file}\n\n"
                f"提示：在 Anki 2.1.54+ 中直接导入该文件，会自动按文件头指令识别逗号分隔、各自牌组（含子牌组）与标签！",
            )
        else:
            total_rows, total_formulas, ok_files, err_count, warn_count = 0, 0, 0, 0, 0
            custom_out = var_custom_out.get().strip()

            for e in entries:
                if custom_out:
                    target_dir = Path(custom_out)
                elif source_folder is not None:
                    rel_parent = e.src_path.parent.relative_to(source_folder)
                    target_dir = source_folder / DEFAULT_OUTPUT_SUBDIR / rel_parent
                else:
                    target_dir = e.src_path.parent / DEFAULT_OUTPUT_SUBDIR

                res = convert_csv_file(e.src_path, target_dir, options, deck=e.deck, tags=e.tags)
                last_output_target = base_out_dir

                if res.error:
                    err_count += 1
                    append_log(f"[失败] {e.src_path.name} -> {res.error}")
                else:
                    ok_files += 1
                    total_rows += res.row_count
                    total_formulas += res.formula_count
                    tag_info = f" | 标签: {res.tags}" if res.tags else ""
                    append_log(
                        f"[成功] {e.src_path.name} → 牌组「{res.deck}」{tag_info} "
                        f"({res.row_count} 张闪卡, {res.formula_count} 处公式)"
                    )
                    for w in res.warnings:
                        warn_count += 1
                        append_log(f"   ⚠ {w}")

            append_log("-" * 65)
            append_log(
                f"完成！成功导出 {ok_files} 个文件（失败 {err_count} 个），"
                f"共 {total_rows} 张闪卡、{total_formulas} 处公式，警告 {warn_count} 条。"
            )
            append_log(f"输出目录：{base_out_dir}")
            btn_open_out.config(state=tk.NORMAL)

            messagebox.showinfo(
                "转换完成",
                f"已导出 {ok_files} 个 CSV 文件（共 {total_rows} 张闪卡，{total_formulas} 处公式）。\n"
                f"输出目录：{base_out_dir}",
            )

    ttk.Button(action_row, text="开始清洗并生成 CSV", command=on_run).pack(side=tk.LEFT, padx=(0, 10))
    btn_open_out = ttk.Button(action_row, text="打开输出文件夹", command=on_open_output, state=tk.DISABLED)
    btn_open_out.pack(side=tk.LEFT)

    log_frame = ttk.LabelFrame(main_frame, text="处理日志", padding=6)
    log_frame.pack(fill=tk.BOTH, expand=False)

    log_text = tk.Text(log_frame, height=8, state=tk.DISABLED, wrap=tk.WORD)
    log_scroll = ttk.Scrollbar(log_frame, orient=tk.VERTICAL, command=log_text.yview)
    log_text.config(yscrollcommand=log_scroll.set)
    log_text.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
    log_scroll.pack(side=tk.RIGHT, fill=tk.Y)

    root.mainloop()


# ============================ CLI 命令行模式 ============================

def run_cli(argv: List[str]) -> int:
    parser = argparse.ArgumentParser(
        description="清洗 Anki 闪卡 CSV 中的 LaTeX 公式为 MathJax，支持 Anki 2.1.54+ 文件头指令与多文件合并"
    )
    parser.add_argument("inputs", nargs="+", help="一个或多个 CSV 文件路径或文件夹路径")
    parser.add_argument("-o", "--output", help="自定义输出文件夹（默认在源文件同目录下生成 Anki_MathJax闪卡）")
    parser.add_argument(
        "-m",
        "--merge",
        nargs="?",
        const=DEFAULT_MERGED_FILENAME,
        default=None,
        help=f"合并为单个 CSV 文件（可选指定文件名，默认 {DEFAULT_MERGED_FILENAME}）",
    )
    parser.add_argument("--parent-deck", default="", help="统一添加父牌组前缀（例如 '大学物理' -> '大学物理::文件名'）")
    parser.add_argument("--deck", default="", help="强制将所有输入文件设为指定牌组（如 '总复习::题库'）")
    parser.add_argument("--tags", default="", help="统一添加标签（多个标签用空格或逗号分隔）")
    parser.add_argument("--notetype", default="", help="可选写入 #notetype:<笔记类型>")
    parser.add_argument("--no-headers", action="store_true", help="独立文件导出时不写入 Anki # 文件头指令")
    parser.add_argument("-r", "--recursive", action="store_true", help="扫描文件夹时包含子文件夹")
    parser.add_argument("--no-escape-lt-gt", action="store_true", help="不将公式内 < > 转为 \\lt \\gt")
    parser.add_argument("--cloze-safe", action="store_true", help="将公式内 }} 拆为 } } 以兼容 Cloze")
    parser.add_argument("--newline-br", action="store_true", help="HTML 模式：换行转为 <br> 并设置 #html:true")
    parser.add_argument("--bom", action="store_true", help="在未启用 # 文件头时输出带 UTF-8 BOM 的 CSV")

    args = parser.parse_args(argv)
    is_merge = args.merge is not None

    options = ConversionOptions(
        escape_lt_gt=not args.no_escape_lt_gt,
        cloze_safe_braces=args.cloze_safe,
        newline_to_br=args.newline_br,
        write_anki_headers=True if is_merge else (not args.no_headers),
        notetype=args.notetype,
        output_utf8_bom=args.bom,
    )

    collected: List[Tuple[Path, Path, str]] = []  # (src_file, default_out_dir, default_deck)
    for raw in args.inputs:
        p = Path(raw).resolve()
        if not p.exists():
            print(f"[错误] 路径不存在: {p}", file=sys.stderr)
            continue
        if p.is_file():
            out_dir = Path(args.output).resolve() if args.output else (p.parent / DEFAULT_OUTPUT_SUBDIR)
            collected.append((p, out_dir, p.stem))
        elif p.is_dir():
            for csv_file in collect_csv_files(p, recursive=args.recursive):
                rel_parent = csv_file.parent.relative_to(p)
                if args.output:
                    out_dir = Path(args.output).resolve() / rel_parent
                else:
                    out_dir = p / DEFAULT_OUTPUT_SUBDIR / rel_parent
                default_deck = "::".join(list(rel_parent.parts) + [csv_file.stem]) if rel_parent.parts else csv_file.stem
                collected.append((csv_file, out_dir, default_deck))

    if not collected:
        print("未找到任何可处理的 CSV 文件。")
        return 1

    file_entries: List[FileEntry] = []
    for src, _, def_deck in collected:
        deck_name = normalize_deck_name(args.deck) if args.deck else def_deck
        if args.parent_deck:
            deck_name = prepend_parent_deck(deck_name, args.parent_deck)
        file_entries.append(FileEntry(src_path=src, deck=deck_name, tags=args.tags))

    if is_merge:
        base_out_dir = Path(args.output).resolve() if args.output else collected[0][1]
        merged_name = args.merge if args.merge.lower().endswith(".csv") else (args.merge + ".csv")
        out_file = base_out_dir / merged_name
        merge_res = merge_csv_entries(file_entries, out_file, options)

        print("已写入 Anki 2.1.54+ 文件头：")
        for h in merge_res.headers_written:
            print(f"  {h}")

        ok, err = 0, 0
        for res in merge_res.file_results:
            if res.error:
                err += 1
                print(f"[失败] {res.src_path} -> {res.error}", file=sys.stderr)
            else:
                ok += 1
                print(f"[已合并] {res.src_path.name} -> 牌组「{res.deck}」 ({res.row_count} 张闪卡, {res.formula_count} 处公式)")
                for w in res.warnings:
                    print(f"  ⚠ {w}")

        print(f"\n合并完成：{out_file}（成功 {ok} 个，失败 {err} 个，共 {merge_res.total_rows} 张闪卡，{merge_res.total_formulas} 处公式）")
        return 0 if err == 0 else 2

    ok, err, total_rows, total_formulas = 0, 0, 0, 0
    for (_, out_dir, _), entry in zip(collected, file_entries):
        res = convert_csv_file(entry.src_path, out_dir, options, deck=entry.deck, tags=entry.tags)
        if res.error:
            err += 1
            print(f"[失败] {entry.src_path} -> {res.error}", file=sys.stderr)
        else:
            ok += 1
            total_rows += res.row_count
            total_formulas += res.formula_count
            print(f"[成功] {entry.src_path.name} -> {res.out_path} [牌组: {res.deck}] ({res.row_count} 张闪卡, {res.formula_count} 处公式)")
            for w in res.warnings:
                print(f"  ⚠ {w}")

    print(f"\n完成：成功 {ok} 个，失败 {err} 个，共 {total_rows} 张闪卡，{total_formulas} 处公式。")
    return 0 if err == 0 else 2


def _ensure_std_streams() -> None:
    """在 PyInstaller --windowed 无控制台模式下安全兜底 stdout/stderr，防止 CLI 调用报错。"""
    import io

    if sys.platform == "win32" and (sys.stdout is None or sys.stderr is None):
        try:
            import ctypes
            if ctypes.windll.kernel32.AttachConsole(-1):
                if sys.stdout is None:
                    sys.stdout = open("CONOUT$", "w", encoding="utf-8", errors="replace")
                if sys.stderr is None:
                    sys.stderr = open("CONOUT$", "w", encoding="utf-8", errors="replace")
        except Exception:
            pass
    if sys.stdout is None:
        sys.stdout = io.StringIO()
    if sys.stderr is None:
        sys.stderr = io.StringIO()


if __name__ == "__main__":
    if len(sys.argv) > 1:
        _ensure_std_streams()
        sys.exit(run_cli(sys.argv[1:]))
    else:
        launch_gui()
