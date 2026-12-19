#!/usr/bin/env python3
"""lifecycle.py — 运行标识、归档与台账复用（0012 FR-23/FR-27/§7.8）。

三条纪律：
  1. **先归档再重跑**：`--from parse|review|final|guard` 前把旧 A11 与旧台账复制到
     `chunk/archive/{run_id}/{corpus_id}/`；归档失败即中止，不写 A11；
  2. **指纹不符即作废**：`--reuse-ledger` 只在 `blocks_sha256` 与当前 A11 一致时生效，
     失配整体作废（禁止用旧文本的判定贴新文本）；
  3. **归档不参与校验**：`chunk/archive/` 可整体删除，不进入 H-1~H-4。
"""
from __future__ import annotations

import re
import shutil
from datetime import datetime
from pathlib import Path
from typing import Any, Iterable

from tools.chunk.qa.ledger import STAGES, read_ledger, rows_sha256

Row = dict[str, Any]
REUSE_TIERS = ("certain", "probable")
# 运行归档目录名；手工归档（a11_pre_0012 等）不匹配，永不清理
RUN_DIR_RE = re.compile(r"^\d{8}-\d{6}$")


def run_id(now: datetime | None = None) -> str:
    """`{YYYYMMDD}-{HHmmss}`：一次管线运行一个，同日多次不覆盖报告。"""
    return (now or datetime.now()).strftime("%Y%m%d-%H%M%S")


def ledger_paths(segment_dir: Path, group: str, stem: str) -> dict[str, Path]:
    """单篇四张台账路径（与 A11 同目录，满足「单本只读写 5 个文件」）。"""
    base = Path(segment_dir) / group
    return {stage: base / f"{stem}.{stage}.jsonl" for stage in STAGES}


def load_ledgers(segment_dir: Path, group: str, stem: str) -> dict[str, list[Row]]:
    """读单篇四张台账；缺文件即空表。"""
    return {stage: read_ledger(path)
            for stage, path in ledger_paths(segment_dir, group, stem).items()}


def archive_dir(chunk_root: Path, run: str, corpus_id: str) -> Path:
    return Path(chunk_root) / "archive" / run / corpus_id


def archive_corpus(chunk_root: Path, run: str, corpus_id: str,
                   files: Iterable[Path]) -> Path:
    """把 A11 与四张台账复制到归档目录（副本，不改源文件）。

    复制前先建目录；任何 OSError 直接上抛——调用方据此拒绝写 A11。
    """
    dest = archive_dir(chunk_root, run, corpus_id)
    dest.mkdir(parents=True, exist_ok=True)
    for path in files:
        path = Path(path)
        if path.exists():
            shutil.copy2(path, dest / path.name)
    return dest


def prune_archives(chunk_root: Path, keep: int) -> list[Path]:
    """只保留最近 `keep` 次**运行**归档（`run_id` 目录）。

    手工归档（如迁移基线 `a11_pre_0012/`）不是运行轨迹，永不参与清理：
    目录名不匹配 `YYYYMMDD-HHmmss` 的一律跳过。
    """
    root = Path(chunk_root) / "archive"
    if keep <= 0 or not root.is_dir():
        return []
    runs = sorted(p for p in root.iterdir()
                  if p.is_dir() and RUN_DIR_RE.match(p.name))
    removed: list[Path] = []
    for path in runs[:max(0, len(runs) - keep)]:
        shutil.rmtree(path, ignore_errors=True)
        removed.append(path)
    return removed


def reuse_ledgers(ledgers: dict[str, list[Row]], *, current_sha: str,
                  min_tier: tuple[str, ...] = REUSE_TIERS) -> tuple[
                      dict[str, list[Row]], list[tuple[str, str]]]:
    """台账复用：指纹一致时只保留 `certain/probable`；失配整体作废。

    返回 (可复用台账, [(stage, review_id), ...] 被丢弃条目)。
    """
    reusable: dict[str, list[Row]] = {}
    dropped: list[tuple[str, str]] = []
    for stage in STAGES:
        rows = ledgers.get(stage) or []
        if not rows:
            reusable[stage] = []
            continue
        if any(str(row.get("blocks_sha256")) != current_sha for row in rows):
            dropped.extend((stage, str(row.get("review_id"))) for row in rows)
            reusable[stage] = []
            continue
        keep_rows = [row for row in rows if row.get("confidence_tier") in min_tier]
        dropped.extend((stage, str(row.get("review_id"))) for row in rows
                       if row.get("confidence_tier") not in min_tier)
        reusable[stage] = keep_rows
    return reusable, dropped


def ledger_fingerprint_matches(ledgers: dict[str, list[Row]], *, a11_sha: str) -> bool:
    """四张台账是否全部绑定到给定 A11 指纹（空表视为匹配）。"""
    return all(
        str(row.get("blocks_sha256")) == a11_sha
        for rows in ledgers.values() for row in rows)


def current_sha(rows: list[Row]) -> str:
    """行序列哈希。台账锚点用 A11 文件字节，不调用本函数。"""
    return rows_sha256(rows)
