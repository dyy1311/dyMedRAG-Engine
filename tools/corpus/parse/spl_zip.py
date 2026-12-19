#!/usr/bin/env python3
"""spl_zip.py — DailyMed SPL zip 套 zip 流式迭代器

职责（batch_parse_spl 与 section 枚举共用，只读）：
  - iter_xml(zip_path)：外层分包 zip → 药品子 zip → 逐条产出 (内层文件名, XML 字节)
  - bundle_order(path)：分包处理顺序键（release 基线先、daily 按日期升序、其他最后）

设计约束：
  - 不落盘解压（内存中 BytesIO 处理单个子包）；
  - 非 zip 条目、子 zip 内的非 XML 文件直接跳过；
  - 截断/损坏的外层 zip 由 zipfile 抛 BadZipFile，调用方决定跳过策略
    （batch_parse_spl 计 bad_bundles，枚举工具同样跳过并记录）。
"""
from __future__ import annotations

import io
import re
import zipfile
from collections.abc import Iterator
from pathlib import Path

_DAILY_RE = re.compile(r"(?:dm|dailymed)_spl_daily_update_(\d{8})\.zip$")


def bundle_order(p: Path | str) -> tuple:
    """排序键：release 基线先、daily 按日期升序后、其他最后。"""
    name = Path(p).name
    if name.startswith("dm_spl_release"):
        return (0, name, "")
    m = _DAILY_RE.search(name)
    if m:
        return (1, m.group(1), name)
    return (2, name, "")


def iter_xml(zip_path: Path) -> Iterator[tuple[str, bytes]]:
    """流式产出外层分包内所有 XML：yield (内层文件名, XML 字节)。"""
    with zipfile.ZipFile(zip_path) as zf:
        for name in zf.namelist():
            if not name.endswith(".zip"):
                continue  # 非药品子包（readme 等）
            inner_raw = zf.read(name)
            with zipfile.ZipFile(io.BytesIO(inner_raw)) as izf:
                for iname in izf.namelist():
                    if not iname.endswith(".xml"):
                        continue
                    yield iname, izf.read(iname)
