#!/usr/bin/env python3
"""update_chunk_manifest.py — A13 总账写入（`chunk/manifest.jsonl`，0012 FR-16）。

一行一个 corpus：11 个既有字段 + `a11_sha256`（放回 + QA 后锁定）+ `ledgers`（四张台账）
+ `blocked_reason`（失败原因）。

写协议：排他锁 → 读全量 → 改目标行/追加 → 按 corpus_id 排序 → tmp+fsync+os.replace，
并做行数校验；禁止按组截断（F57 回归）。
退出码：0 通过 / 1 发现项 / 2 并发写或用法错误。
"""
from __future__ import annotations

import argparse
import sys
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT))

from tools.chunk import config as cc  # noqa: E402
from tools.chunk import scope as chunk_scope  # noqa: E402
from tools.chunk.manifest import store  # noqa: E402
from tools.chunk.qa import pipeline as pl  # noqa: E402
from tools.corpus.log import get_logger, setup_logging  # noqa: E402

log = get_logger(__name__)


def resolve_status(doc, segment_dir: Path) -> tuple[str, str | None]:
    """按磁盘实际产物判定 `chunk_status`：A11 缺 → input_error；台账缺 → ledger_invalid。

    这样修好失败篇后重跑记账能把 `failed` 纠正为 `ready`（不再沿用上一行状态）。
    """
    if not pl.a11_path(doc, segment_dir).exists():
        return "failed", "input_error"
    missing = [stage for stage, path in pl.ledger_paths(doc, segment_dir).items()
               if not Path(path).exists()]
    if missing:
        return "failed", "ledger_invalid"
    return "ready", None


def run(scope, *, segment_dir: Path, chunk_root: Path, apply: bool = False,
        drop: list[str] | None = None, now: str | None = None) -> dict:
    """按范围记账；`drop` 显式删除指定 corpus（同时要求已归档其 5 个文件）。"""
    path = store.default_path(chunk_root)
    existing = store.read(path)
    by_id = {str(row["corpus_id"]): row for row in existing}
    ts = now or datetime.now().isoformat(timespec="seconds")
    updates = []
    for doc in scope.to_process:
        prev = by_id.get(doc.corpus_id)
        if prev is not None and prev.get("input_sha256") != doc.sha256:
            log.warning(f"[manifest] {doc.corpus_id} 输入已变，等待 ① parse 重建后再记账")
        status, reason = resolve_status(doc, segment_dir)
        updates.append(pl.build_manifest_row(
            doc, segment_dir=segment_dir, chunk_root=chunk_root,
            status=status, blocked_reason=reason, previous=prev, now=ts))
    merged = store.merge(existing, updates, drop=drop or [])
    if apply:
        store.write(path, merged, expected_rows=len(existing))
        log.info(f"[manifest] {len(merged)} 行（写入 {len(updates)} 行，"
                 f"删除 {len(drop or [])} 行）")
    else:
        log.info(f"[manifest] {len(merged)} 行（dry-run）")
    return {"rows": merged, "changed": len(updates), "path": str(path)}


def main() -> int:
    ap_ = argparse.ArgumentParser(description="A13 总 manifest 写入（chunk/manifest.jsonl）")
    group = ap_.add_mutually_exclusive_group()
    group.add_argument("--corpus")
    group.add_argument("--group")
    group.add_argument("--new-only", action="store_true")
    group.add_argument("--changed-only", action="store_true")
    group.add_argument("--all", action="store_true")
    modes = ap_.add_mutually_exclusive_group()
    modes.add_argument("--dry-run", action="store_true", help="只出计划（默认）")
    modes.add_argument("--apply", action="store_true", help="写 manifest")
    modes.add_argument("--verify", action="store_true", help="只读校验 H-3/H-4")
    ap_.add_argument("--force", action="store_true", help="忽略 --skip-ready")
    ap_.add_argument("--drop", action="append", default=[], help="显式删除 corpus 行")
    a = ap_.parse_args()
    chunk_root = cc.chunk_root()
    path = store.default_path(chunk_root)
    try:
        scope = chunk_scope.resolve(
            corpus=a.corpus, group=a.group, new_only=a.new_only,
            changed_only=a.changed_only, all_docs=a.all,
            chunk_rows=store.read(path), skip_ready=not a.force, force=a.force)
    except chunk_scope.ScopeError as exc:
        ap_.error(str(exc))
    print(chunk_scope.format_plan(scope))

    if a.verify:
        rows = store.read(path)
        bad = [r for r in rows if r.get("chunk_status") != "ready"
               or not r.get("a11_sha256") or len(r.get("ledgers") or []) != 4]
        for row in bad:
            log.error(f"[verify] {row['corpus_id']}: "
                      f"status={row.get('chunk_status')} "
                      f"a11={bool(row.get('a11_sha256'))} "
                      f"ledgers={len(row.get('ledgers') or [])}")
        return 1 if bad else 0

    if a.drop:
        from tools.chunk.qa import ledger as lg
        from tools.chunk.qa import lifecycle as lc

        run_id = lc.run_id()
        rows = store.read(path)
        for cid in a.drop:
            row = next((r for r in rows if r["corpus_id"] == cid), None)
            if not row or not row.get("blocks_path"):
                continue
            a11 = chunk_root / str(row["blocks_path"])
            stem = a11.name[: -len(".blocks.jsonl")] if a11.name.endswith(".blocks.jsonl") \
                else a11.stem
            files = [a11] + [a11.parent / f"{stem}.{stage}.jsonl" for stage in lg.STAGES]
            lc.archive_corpus(chunk_root, run_id, cid, files)

    try:
        r = run(scope, segment_dir=cc.dir("segment"), chunk_root=chunk_root,
                apply=a.apply, drop=a.drop)
    except store.ManifestLocked as exc:
        log.error(f"[fail] {exc}")
        return 2
    except store.ManifestConflict as exc:
        log.error(f"[fail] {exc}")
        return 1
    return 0


if __name__ == "__main__":
    setup_logging()
    sys.exit(main())
