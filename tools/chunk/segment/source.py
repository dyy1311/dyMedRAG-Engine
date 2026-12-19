#!/usr/bin/env python3
"""source.py — chunk 输入解析（corpus `ingest` 最终态 + 双账本指纹）。

规则：
  - 输入只取 corpus ingest 文本投影（.md/.txt/.html/.htm），不读 cleaned/parsed/raw；
  - corpus_id/元数据来自层 manifest（files.ingest 优先，缺则 path），禁止文件名反推；
  - `input_sha256` 必须等于 MANIFEST sha256 与实际文件 sha256（H-2）；
  - 空文件、扩展名越界、HTML 未投影、corpus_id 重复、MANIFEST 缺条目 → SourceError。
"""
from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from pathlib import Path

from tools.chunk import config as cc
from tools.corpus import config as corpus_cfg
from tools.corpus.field_contract import (
    license_status_default,
    reference_role_for_layer,
    reference_role_issues,
)
from tools.corpus.metadata import layer_from_path

SUFFIXES = {".md", ".txt", ".html", ".htm"}
HTML_RAW_MARKS = ("<script", "<body", "<html")
# 0008 首发范围（chunk_config.yaml → source 段，config.excluded_groups()/excluded_layers() 消费）：
# L1 + L4 教材/指南；L2/L3 为结构化记录、L4 StatPearls 已有独立 sidecar 机制。扩范围只改 config，不改代码。


class SourceError(ValueError):
    """输入不满足 chunk 契约（H-1/H-2 前置或格式越界）。"""


@dataclass
class SourceDoc:
    corpus_id: str
    group: str
    layer: str
    source_type: str
    license: str
    license_status: str
    reference_role: str
    subject: str
    year: object
    year_status: str
    rel_path: str
    path: Path
    sha256: str
    line_count: int

    def to_meta(self) -> dict:
        """继承字段（只复制，不重推导）。"""
        return {
            "corpus_id": self.corpus_id,
            "layer": self.layer,
            "source_type": self.source_type,
            "license": self.license,
            "license_status": self.license_status,
            "reference_role": self.reference_role,
            "subject": self.subject,
            "year": self.year,
            "year_status": self.year_status,
        }


def _manifest_entries(manifest_path: Path) -> dict[str, dict]:
    raw = json.loads(manifest_path.read_text(encoding="utf-8"))
    entries = raw.get("entries", raw) if isinstance(raw, dict) else raw
    return {e["path"]: e for e in entries if isinstance(e, dict) and e.get("path")}


def _layer_rows(ingest_root: Path) -> list[tuple[Path, dict]]:
    rows: list[tuple[Path, dict]] = []
    for mf in sorted(ingest_root.glob("*/_manifest.jsonl")):
        for line in mf.read_text(encoding="utf-8").splitlines():
            if line.strip():
                rows.append((mf, json.loads(line)))
    return rows


def _default_role(layer: str) -> str:
    """层默认 reference_role（0002 v1.5：L6 ⇒ supplementary）；未知层回落 primary。"""
    try:
        return reference_role_for_layer(layer)
    except KeyError:
        return "primary"


def _read_text(path: Path) -> str:
    data = path.read_bytes()
    text = data.decode("utf-8-sig")
    if "\r" in text:
        text = text.replace("\r\n", "\n").replace("\r", "\n")
    return text


def _check_html(text: str, rel: str) -> None:
    head = text[:4000].lower()
    if any(mark in head for mark in HTML_RAW_MARKS):
        raise SourceError(
            f"HTML 未投影：{rel} 含原始标签（<html/<body/<script）；"
            "请在 corpus 阶段转成文本投影后入 ingest")


def read_source(doc: SourceDoc) -> list[str]:
    """读取输入文本行（已 BOM/CRLF 归一）；.html 需为文本投影。"""
    text = _read_text(doc.path)
    if doc.path.suffix.lower() in {".html", ".htm"}:
        _check_html(text, doc.rel_path)
    return text.splitlines()


def _collect(group: str | None, ingest_root: Path | None,
             manifest_path: Path | None) -> tuple[list[SourceDoc], list[tuple[str, str]]]:
    """按层 manifest 顺序枚举输入；单篇错误不中断（返回 errors 列表）。"""
    ing = ingest_root or (corpus_cfg.corpus_root() / "ingest")
    man = manifest_path or corpus_cfg.manifest_path()
    entries = _manifest_entries(man)
    docs: list[SourceDoc] = []
    errors: list[tuple[str, str]] = []
    seen: dict[str, str] = {}
    for mf, row in _layer_rows(ing):
        grp = mf.parent.name
        if group and group != "all" and grp != group:
            continue
        if grp in cc.excluded_groups() or row.get("layer") in cc.excluded_layers():
            continue
        # 组级兜底：层字段大小写/缺失异常时，仍按组名推导层，避免排除层被漏放进来
        if layer_from_path(f"ingest/{grp}/_") in cc.excluded_layers():
            continue
        rel = (row.get("files") or {}).get("ingest") or row.get("path")
        if not rel or Path(rel).name.startswith("_"):
            continue
        suffix = Path(rel).suffix.lower()
        if suffix not in SUFFIXES:
            errors.append((rel, f"扩展名不受支持：{rel}（允许 {sorted(SUFFIXES)}）"))
            continue
        path = ing.parent / rel
        if not path.exists():
            errors.append((rel, f"输入文件不存在：{rel}"))
            continue
        expected = (entries.get(rel) or {}).get("sha256")
        if not expected:
            errors.append((rel, f"MANIFEST 缺条目：{rel}（H-2 无锚点，拒绝运行）"))
            continue
        text = _read_text(path)
        actual = hashlib.sha256(path.read_bytes()).hexdigest()
        if actual != expected:
            errors.append((rel, f"H-2 指纹失配：{rel}（MANIFEST {expected[:12]}… ≠ 实际 {actual[:12]}…）"))
            continue
        if suffix in {".html", ".htm"}:
            _check_html(text, rel)
        lines = text.splitlines()
        if not lines:
            errors.append((rel, f"空文件：{rel}（0 行，拒绝产出）"))
            continue
        cid = row["corpus_id"]
        if cid in seen:
            errors.append((rel, f"corpus_id 重复：{cid}（{seen[cid]} 与 {rel}）"))
            continue
        seen[cid] = rel
        lic = row.get("license") or "unknown"
        layer_tag = str(row.get("layer", "")).strip().upper()
        role = str(row.get("reference_role") or "").strip() or _default_role(layer_tag)
        role_bad = reference_role_issues(
            {"layer": layer_tag, "reference_role": role})
        if role_bad:
            errors.append((rel, role_bad[0]))
            continue
        docs.append(SourceDoc(
            corpus_id=cid, group=grp, layer=layer_tag,
            source_type=row.get("source_type", ""), license=lic,
            license_status=row.get("license_status") or license_status_default(lic),
            reference_role=role,
            subject=row.get("subject", ""), year=row.get("year"),
            year_status=row.get("year_status", "unknown"),
            rel_path=rel, path=path, sha256=actual, line_count=len(lines),
        ))
    return docs, errors


def iter_sources(group: str | None = None, *, ingest_root: Path | None = None,
                 manifest_path: Path | None = None) -> list[SourceDoc]:
    """枚举待处理输入（严格模式：任一输入不合规则整批拒绝）。"""
    docs, errors = _collect(group, ingest_root, manifest_path)
    if errors:
        raise SourceError(errors[0][1])
    if not docs:
        raise SourceError(f"没有可处理的输入（group={group}）")
    return docs


def iter_sources_tolerant(group: str | None = None, *, ingest_root: Path | None = None,
                          manifest_path: Path | None = None
                          ) -> tuple[list[SourceDoc], list[tuple[str, str]]]:
    """容错模式：返回 (可用输入, [(相对路径, 原因)])，供范围解析做单篇失败隔离。"""
    return _collect(group, ingest_root, manifest_path)
