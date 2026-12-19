#!/usr/bin/env python3
"""granularity.py — 入库粒度判定（Q13 / I-18）。

硬规则：书籍/指南一律**作品级（整本）**入库；章节级必须先合并。
本模块只读层 manifest 行（不扫目录、不写文件），由 `audit_fields`（阻断）
与 `corpus_patrol`（告警）共用，避免第二套实现。

判定：
  G-1 同一 group 内，source_type ∈ {textbook, guideline} 且同一 title 对应
      ≥2 个不同 ingest 文件 → 章节级嫌疑；
  G-2 同一 group 内，ingest 文件名匹配 `^\\d+(\\.\\d+)+[_-]`（如 1.01_）
      且 ≥ MIN_CHAPTER_FILES 个 → 章节级。
豁免：l4_statpearls / layer ∈ {L2,L3,L5,L6} / 非 ingest 路径 / `_` 前缀 sidecar。
"""
from __future__ import annotations

import re
from collections import defaultdict
from dataclasses import dataclass
from pathlib import Path

MIN_CHAPTER_FILES = 3
EXEMPT_GROUPS = {"l4_statpearls"}
EXEMPT_LAYERS = {"L2", "L3", "L5", "L6"}
GRANULAR_SOURCE_TYPES = {"textbook", "guideline"}
CHAPTER_FILE_RE = re.compile(r"^\d+(?:\.\d+)+[_-]")


@dataclass
class Violation:
    code: str
    group: str
    corpus_id: str
    detail: str

    def as_dict(self) -> dict:
        return {"code": self.code, "group": self.group,
                "corpus_id": self.corpus_id, "detail": self.detail}


def _ingest_rel(row: dict) -> str | None:
    rel = (row.get("files") or {}).get("ingest") or row.get("path") or ""
    if not rel.startswith("ingest/"):
        return None
    name = Path(rel).name
    if name.startswith("_"):
        return None
    if Path(rel).suffix.lower() not in {".md", ".txt"}:
        return None
    return rel


def detect(layer_rows: list[tuple[Path, dict]],
           *, min_chapter_files: int = MIN_CHAPTER_FILES) -> list[Violation]:
    """按层 manifest 行判定粒度违规；返回空列表 = 通过。"""
    groups: dict[str, list[tuple[dict, str]]] = defaultdict(list)
    for mf, row in layer_rows:
        group = Path(mf).parent.name
        if group in EXEMPT_GROUPS or row.get("layer") in EXEMPT_LAYERS:
            continue
        if row.get("source_type") not in GRANULAR_SOURCE_TYPES:
            continue
        rel = _ingest_rel(row)
        if rel is None:
            continue
        groups[group].append((row, rel))

    out: list[Violation] = []
    for group, items in sorted(groups.items()):
        by_title: dict[str, list[str]] = defaultdict(list)
        for row, _ in items:
            title = str(row.get("title") or "").strip()
            if title:
                by_title[title].append(row.get("corpus_id", ""))
        for title, cids in by_title.items():
            if len(cids) >= 2:
                out.append(Violation(
                    "G-1", group, cids[0],
                    f"同一书名 {title!r} 对应 {len(cids)} 个 ingest 文件"
                    f"（{', '.join(cids[:4])}{'…' if len(cids) > 4 else ''}）"))
        chapters = [row for row, rel in items if CHAPTER_FILE_RE.match(Path(rel).name)]
        if len(chapters) >= min_chapter_files:
            out.append(Violation(
                "G-2", group, chapters[0].get("corpus_id", ""),
                f"章节式文件名 {len(chapters)} 个（阈值 {min_chapter_files}），未归并为作品级"))
    return out


def load_layer_rows(ingest_root: Path) -> list[tuple[Path, dict]]:
    """读取 `corpus/ingest/*/_manifest.jsonl`（只读；不递归、不扫目录猜粒度）。"""
    import json

    rows: list[tuple[Path, dict]] = []
    for mf in sorted(ingest_root.glob("*/_manifest.jsonl")):
        for line in mf.read_text(encoding="utf-8").splitlines():
            if line.strip():
                rows.append((mf, json.loads(line)))
    return rows
