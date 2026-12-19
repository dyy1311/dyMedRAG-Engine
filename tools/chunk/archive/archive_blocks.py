#!/usr/bin/env python3
"""archive_blocks.py — 按 corpus_id 归档区块 A11 与总账 A13。

删行沿用 `manifest.store.merge(drop=...)`。本工具在删行之前把该篇产物复制进
`chunk/archive/blocks/{corpus_id}/`，并把 A13 原行写入 `chunk/archive/archive_manifest.jsonl`。
覆盖前的 run_id 副本仍由 `qa.lifecycle` 写在 `chunk/archive/{run_id}/`，那是重跑中间件，
不是这篇的正式归档账。

用法（仓库根，默认不写盘）：
  python -m tools.chunk.archive.archive_blocks --corpus <corpus_id>
  python -m tools.chunk.archive.archive_blocks --corpus <corpus_id> --apply
  python -m tools.chunk.archive.archive_blocks --verify
"""
from __future__ import annotations

import argparse
import hashlib
import json
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT))

from tools.chunk import config as cc  # noqa: E402
from tools.chunk.manifest import store  # noqa: E402
from tools.chunk.qa.ledger import STAGES  # noqa: E402
from tools.corpus.log import get_logger, setup_logging  # noqa: E402

log = get_logger(__name__)


def _now() -> str:
    return datetime.now(timezone(timedelta(hours=8))).isoformat(timespec="seconds")


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def archive_manifest_path(chunk_root: Path) -> Path:
    return Path(chunk_root) / "archive" / "archive_manifest.jsonl"


def blocks_dir(chunk_root: Path, corpus_id: str) -> Path:
    return Path(chunk_root) / "archive" / "blocks" / corpus_id


def _read_jsonl(path: Path) -> list[dict]:
    if not path.exists():
        return []
    rows = []
    for line in path.read_text(encoding="utf-8").splitlines():
        if line.strip():
            rows.append(json.loads(line))
    return rows


def _write_jsonl(path: Path, rows: list[dict]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        "".join(json.dumps(row, ensure_ascii=False) + "\n" for row in rows),
        encoding="utf-8",
    )


def source_files(chunk_root: Path, row: dict) -> list[Path]:
    """A11、四张审核台账、版本文件。缺版本文件不编造。"""
    rel = str(row.get("blocks_path") or "")
    if not rel:
        raise ValueError(f"{row.get('corpus_id')} 缺 blocks_path")
    a11 = Path(chunk_root) / rel
    stem = a11.name[: -len(".blocks.jsonl")] if a11.name.endswith(".blocks.jsonl") else a11.stem
    files = [a11]
    files.extend(a11.parent / f"{stem}.{stage}.jsonl" for stage in STAGES)
    version = a11.parent / f"{stem}.version.jsonl"
    if version.exists():
        files.append(version)
    return files


def plan(chunk_root: Path, corpus_ids: list[str]) -> dict:
    rows = store.read(store.default_path(chunk_root))
    by_id = {str(row["corpus_id"]): row for row in rows}
    missing = [cid for cid in corpus_ids if cid not in by_id]
    items = []
    for cid in corpus_ids:
        row = by_id.get(cid)
        if row is None:
            continue
        files = source_files(chunk_root, row)
        items.append({
            "corpus_id": cid,
            "layer": row.get("layer"),
            "input_sha256": row.get("input_sha256"),
            "blocks_sha256": row.get("blocks_sha256"),
            "a11_sha256": row.get("a11_sha256"),
            "files": [str(path.relative_to(chunk_root)) if path.is_relative_to(chunk_root) else str(path)
                      for path in files],
            "present": [path.exists() for path in files],
        })
    return {"items": items, "missing": missing, "active_rows": len(rows)}


def apply_one(chunk_root: Path, corpus_id: str, *, reason: str) -> dict:
    """复制产物、写归档账、删活跃文件、从 A13 删行。"""
    path = store.default_path(chunk_root)
    rows = store.read(path)
    row = next((item for item in rows if str(item["corpus_id"]) == corpus_id), None)
    if row is None:
        raise ValueError(f"A13 没有 {corpus_id}")
    files = source_files(chunk_root, row)
    missing = [str(item) for item in files if not item.exists()]
    if missing:
        raise ValueError(f"{corpus_id} 缺文件: {missing}")
    dest = blocks_dir(chunk_root, corpus_id)
    dest.mkdir(parents=True, exist_ok=True)
    copied = []
    for src in files:
        target = dest / src.name
        target.write_bytes(src.read_bytes())
        copied.append({
            "name": src.name,
            "origin": str(src.relative_to(chunk_root)),
            "archive_path": str(target.relative_to(chunk_root)),
            "sha256": _sha256(target),
        })
    record = {
        "corpus_id": corpus_id,
        "layer": row.get("layer"),
        "reason": reason,
        "archived_at": _now(),
        "input_path": row.get("input_path"),
        "input_sha256": row.get("input_sha256"),
        "blocks_sha256": row.get("blocks_sha256"),
        "a11_sha256": row.get("a11_sha256"),
        "ledgers": row.get("ledgers") or [],
        "files": copied,
        "a13": row,
    }
    manifest = archive_manifest_path(chunk_root)
    existing = [item for item in _read_jsonl(manifest) if item.get("corpus_id") != corpus_id]
    existing.append(record)
    _write_jsonl(manifest, existing)
    for src in files:
        src.unlink()
    store.write(path, store.merge(rows, [], drop=[corpus_id]), expected_rows=len(rows))
    return record


def verify(chunk_root: Path) -> list[str]:
    """归档账能对上文件字节，且这些 corpus_id 已不在活跃 A13。"""
    issues: list[str] = []
    active = {str(row["corpus_id"]) for row in store.read(store.default_path(chunk_root))}
    manifest = archive_manifest_path(chunk_root)
    if not manifest.exists():
        return []
    for record in _read_jsonl(manifest):
        cid = str(record.get("corpus_id") or "")
        if cid in active:
            issues.append(f"{cid} 仍在 A13")
        for item in record.get("files") or []:
            path = Path(chunk_root) / str(item["archive_path"])
            if not path.exists():
                issues.append(f"{cid} 归档文件不存在 {item['archive_path']}")
                continue
            digest = _sha256(path)
            if digest != item.get("sha256"):
                issues.append(f"{cid} {item['name']} sha256 失配")
        a13 = record.get("a13") or {}
        if a13.get("a11_sha256") != record.get("a11_sha256"):
            issues.append(f"{cid} 归档账 a11_sha256 与保留的 A13 行不一致")
    return issues


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="归档 A11/A13 后从活跃总账删行")
    parser.add_argument("--corpus", action="append", default=[], help="要归档的 corpus_id，可重复")
    parser.add_argument("--reason", default="literature_retired", help="写入归档账的原因")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--dry-run", action="store_true", help="只打印计划（默认）")
    mode.add_argument("--apply", action="store_true", help="写归档账并删活跃行")
    mode.add_argument("--verify", action="store_true", help="核对归档账与文件")
    parser.add_argument("--chunk-root", type=Path, default=None)
    args = parser.parse_args(argv)
    chunk_root = args.chunk_root or cc.chunk_root()
    if args.verify:
        issues = verify(chunk_root)
        for item in issues:
            log.error(f"[verify] {item}")
        log.info(f"[verify] {'通过' if not issues else str(len(issues)) + ' 项'}")
        return 1 if issues else 0
    if not args.corpus:
        parser.error("需要 --corpus")
    report = plan(chunk_root, args.corpus)
    for item in report["items"]:
        log.info(f"[plan] {item['corpus_id']} files={len(item['files'])} "
                 f"a11={str(item['a11_sha256'] or '')[:12]}")
    for cid in report["missing"]:
        log.error(f"[plan] A13 没有 {cid}")
    if report["missing"]:
        return 1
    if not args.apply:
        log.info(f"[dry-run] {len(report['items'])} 篇，不写盘")
        return 0
    for cid in args.corpus:
        record = apply_one(chunk_root, cid, reason=args.reason)
        log.info(f"[apply] {cid} → {len(record['files'])} 个文件")
    issues = verify(chunk_root)
    if issues:
        for item in issues:
            log.error(f"[verify] {item}")
        return 1
    return 0


if __name__ == "__main__":
    setup_logging()
    sys.exit(main())
