#!/usr/bin/env python3
"""scope.py — 五步共用的运行范围解析与计划打印（0012 FR-21/§7.8）。

优先级：`--corpus` > `--group` > `--new-only` > `--changed-only` > `--all`（默认）。
任何模式都先出计划（`to_process / to_skip / rejected`），`--dry-run` 为默认。

范围只决定「处理哪些 corpus」，不改变单篇内的判定逻辑。
"""
from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from tools.chunk import config as cc
from tools.chunk.segment.source import SourceDoc, iter_sources_tolerant
from tools.corpus.metadata import layer_from_path

MODES = ("corpus", "group", "new-only", "changed-only", "all")
SUFFIXES = {".md", ".txt", ".html", ".htm"}


class ScopeError(ValueError):
    """范围参数冲突。"""


@dataclass
class RunScope:
    mode: str
    requested: str | None
    to_process: list[SourceDoc] = field(default_factory=list)
    skipped: list[tuple[str, str]] = field(default_factory=list)
    rejected: list[tuple[str, str]] = field(default_factory=list)
    new: list[str] = field(default_factory=list)
    rerun: list[str] = field(default_factory=list)
    error: str | None = None

    @property
    def corpus_ids(self) -> list[str]:
        return [doc.corpus_id for doc in self.to_process]

    def to_dict(self) -> dict[str, Any]:
        return {
            "requested": self.requested, "mode": self.mode,
            "to_process": self.corpus_ids,
            "skipped": [{"corpus_id": cid, "reason": why} for cid, why in self.skipped],
            "new": list(self.new), "rerun": list(self.rerun),
            "failed": [{"corpus_id": cid, "reason": why} for cid, why in self.rejected],
        }


def _ingest_root() -> Path:
    from tools.corpus import config as corpus_cfg
    return corpus_cfg.corpus_root() / "ingest"


def layer_manifest_files(ingest_root: Path) -> list[Path]:
    """ingest 下所有层账本：`_manifest.jsonl` 与 L5/L6 的 `*_manifest.jsonl`。

    L5/L6 的账本名与其余层不同（`literature_manifest.jsonl` /
    `literature_l6_manifest.jsonl`，字段契约 D-3），此前只 glob `_manifest.jsonl`
    导致 349 个文献 txt 永远「未登记」而被 `--new-only` 误报为 stray。
    """
    files = set(ingest_root.glob("*/_manifest.jsonl"))
    files |= {p for p in ingest_root.glob("*/*_manifest.jsonl") if p.is_file()}
    return sorted(files)


def registered_rels(ingest_root: Path) -> set[str]:
    """层 manifest 已登记的 ingest 相对路径集合（含文献层账本）。"""
    rels: set[str] = set()
    for manifest in layer_manifest_files(ingest_root):
        for line in manifest.read_text(encoding="utf-8").splitlines():
            if not line.strip():
                continue
            row = json.loads(line)
            rel = (row.get("files") or {}).get("ingest") or row.get("path")
            if rel:
                rels.add(str(rel))
    return rels


def _group_layer(group: str) -> str:
    """组名 → 层（`l6_literature` → `L6`）；唯一实现复用 `metadata.layer_from_path`。"""
    return layer_from_path(f"ingest/{group}/_")


def stray_ingest_files(ingest_root: Path, *, groups: set[str] | None = None) -> list[str]:
    """ingest 里存在但层 manifest 未登记的文本文件（`--new-only` 的 `input_error` 源）。

    排除层（chunk_config.source.excluded_layers）整层不参与 stray 判定——它们本就不在
    chunk 输入范围，报「未登记」只会制造噪声，且会掩盖真正的漏登记。
    """
    known = registered_rels(ingest_root)
    excluded = cc.excluded_layers()
    stray: list[str] = []
    for path in sorted(ingest_root.glob("*/*")):
        if not path.is_file() or path.name.startswith("_"):
            continue
        if path.suffix.lower() not in SUFFIXES:
            continue
        if groups and path.parent.name not in groups:
            continue
        if _group_layer(path.parent.name) in excluded:
            continue
        rel = path.relative_to(ingest_root.parent).as_posix()
        if rel not in known:
            stray.append(rel)
    return stray


def resolve(*, corpus: str | None = None, group: str | None = None,
            new_only: bool = False, changed_only: bool = False,
            all_docs: bool = False, ingest_root: Path | None = None,
            manifest_path: Path | None = None,
            chunk_rows: list[dict] | None = None,
            skip_ready: bool = True, force: bool = False) -> RunScope:
    """解析范围 → RunScope；多个互斥参数同时给出时抛 ScopeError。"""
    chosen = [flag for flag, on in (("corpus", bool(corpus)), ("group", bool(group)),
                                    ("new-only", new_only), ("changed-only", changed_only),
                                    ("all", all_docs)) if on]
    if len(chosen) > 1:
        raise ScopeError(f"范围参数互斥，同时给出：{', '.join(chosen)}")
    mode = chosen[0] if chosen else "all"
    requested = corpus or group or (None if mode == "all" else mode)
    rows = {str(row.get("corpus_id")): row for row in (chunk_rows or [])}
    scope = RunScope(mode=mode, requested=requested)

    if mode == "new-only":
        root = ingest_root or _ingest_root()
        scope.rejected.extend(
            (rel, "input_error")
            for rel in stray_ingest_files(root, groups={group} if group else None))

    docs, errors = iter_sources_tolerant(group, ingest_root=ingest_root,
                                         manifest_path=manifest_path)
    scope.rejected.extend((rel, "input_error") for rel, _ in errors)
    if errors:
        scope.error = "; ".join(reason for _, reason in errors)

    for doc in docs:
        if mode == "corpus" and doc.corpus_id != corpus:
            scope.skipped.append((doc.corpus_id, "explicit_scope"))
            continue
        row = rows.get(doc.corpus_id)
        if mode == "new-only":
            if row is not None:
                scope.skipped.append((doc.corpus_id, "in_manifest"))
                continue
            scope.new.append(doc.corpus_id)
        if mode == "changed-only":
            if row is not None and str(row.get("input_sha256")) == doc.sha256:
                scope.skipped.append((doc.corpus_id, "unchanged"))
                continue
            scope.rerun.append(doc.corpus_id)
        if skip_ready and not force and row is not None and mode in {"all", "group"}:
            if (row.get("chunk_status") == "ready"
                    and str(row.get("input_sha256")) == doc.sha256
                    and bool(row.get("a11_sha256"))):
                scope.skipped.append((doc.corpus_id, "ready+unchanged"))
                continue
        scope.to_process.append(doc)
    return scope


def format_plan(scope: RunScope) -> str:
    """计划文本（先打印计划，再由调用方决定是否 `--apply`）。"""
    lines = [f"[plan] mode={scope.mode} requested={scope.requested} "
             f"to_process={len(scope.to_process)} to_skip={len(scope.skipped)} "
             f"rejected={len(scope.rejected)}"]
    for doc in scope.to_process:
        lines.append(f"  process  {doc.corpus_id}  reason={scope.mode}")
    for cid, why in scope.skipped:
        lines.append(f"  skip     {cid}  reason={why}")
    for cid, why in scope.rejected:
        lines.append(f"  rejected {cid}  reason={why}")
    if scope.error:
        lines.append(f"  error    {scope.error}")
    return "\n".join(lines)
