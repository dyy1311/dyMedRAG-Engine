#!/usr/bin/env python3
"""writeback_manifest.py — 高权限总账指针回写。人工在重跑账本之后执行。

单独跑 ②③⑤ 时，账本文件已经封口，总账里的 ledgers[].sha256 仍是旧值。
本工具只把四本账本的当前文件字节抄进已有总账行，并在指针变化时改 updated_at。

不改 A11，不重封账本行，不改 chunk_status / blocked_reason / content_types。
A11 文件字节若不等于版本记录里的 final_sha256，拒绝写入。那种情况走 hashchain。
`--all` 与 `--corpus` 互斥。任一篇契约不满足则整批不写，并打印该篇原因。
"""
from __future__ import annotations

import argparse
import sys
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT))

from tools.chunk import config as cc  # noqa: E402
from tools.chunk.manifest import store  # noqa: E402
from tools.chunk.qa import hashchain as hc  # noqa: E402
from tools.chunk.qa import ledger as lg  # noqa: E402


class WritebackError(ValueError):
    """指针不能回写。不改总账。"""


def ledger_paths(a11: Path) -> dict[str, Path]:
    name = a11.name
    suffix = ".blocks.jsonl"
    if not name.endswith(suffix):
        raise WritebackError(f"A11 文件名不是 {{stem}}.blocks.jsonl: {name}")
    stem = name[: -len(suffix)]
    return {stage: a11.with_name(lg.ledger_filename(stem, stage)) for stage in lg.STAGES}


def _sig(rows: list[dict] | None) -> dict[str, str]:
    return {str(item.get("ledger_id")): str(item.get("sha256")) for item in (rows or [])}


def plan_row(row: dict, *, chunk_root: Path, now: str) -> tuple[dict, list[str]]:
    """返回拟写入的行，以及变化说明。巡检失败则抛错。"""
    cid = str(row.get("corpus_id") or "")
    rel = str(row.get("blocks_path") or "")
    if not rel:
        raise WritebackError(f"{cid} 缺 blocks_path")
    a11 = chunk_root / rel
    if not a11.is_file():
        raise WritebackError(f"{cid} 缺 A11：{a11}")
    versions = hc.read_versions(a11)
    if not versions or not str(versions[-1].get("final_sha256") or ""):
        raise WritebackError(f"{cid} 尚未写入 final_sha256，先跑完 ④")
    version = versions[-1]
    baseline = str(version["baseline_sha256"])
    final = str(version["final_sha256"])
    file_sha = store.sha256_file(a11)
    if file_sha != final or str(row.get("a11_sha256") or "") != final:
        raise WritebackError(f"{cid} 的 A11 字节与终版不一致，改走 hashchain")
    if str(row.get("blocks_sha256") or "") != baseline:
        raise WritebackError(f"{cid} 的 blocks_sha256 不是当前基准，改走 hashchain")
    paths = ledger_paths(a11)
    updated = dict(row)
    updated["ledgers"] = hc.file_refs(cid, paths, chunk_root=chunk_root)
    old = _sig(row.get("ledgers"))
    new = _sig(updated["ledgers"])
    changes = [
        f"{lid} {(old.get(lid) or '缺')[:12]} -> {(new.get(lid) or '缺')[:12]}"
        for lid in sorted(set(old) | set(new))
        if old.get(lid) != new.get(lid)
    ]
    if changes:
        updated["updated_at"] = now
    try:
        hc.inspect(a11=a11, paths=paths, manifest_row=updated)
    except hc.HashChainError as exc:
        raise WritebackError(f"{cid} 巡检未过：{exc}") from exc
    return updated, changes


def run(corpus_ids: list[str], *, chunk_root: Path, apply: bool) -> int:
    path = store.default_path(chunk_root)
    existing = store.read(path)
    by_id = {str(row["corpus_id"]): row for row in existing}
    if not corpus_ids:
        print("总账没有可回写的篇", file=sys.stderr)
        return 1
    now = datetime.now().isoformat(timespec="seconds")
    updates: list[dict] = []
    for cid in corpus_ids:
        row = by_id.get(cid)
        if row is None:
            print(f"{cid} 总账没有这一篇", file=sys.stderr)
            return 1
        try:
            updated, changes = plan_row(row, chunk_root=chunk_root, now=now)
        except WritebackError as exc:
            print(str(exc), file=sys.stderr)
            return 1
        if not changes:
            print(f"{cid} 指针已一致")
            continue
        for line in changes:
            print(f"{cid} {line}")
        updates.append(updated)
    if not apply:
        print(f"dry-run：{len(updates)} 行待写，未落盘")
        return 0
    if not updates:
        print("无需写入")
        return 0
    try:
        store.write(path, store.merge(existing, updates), expected_rows=len(existing))
    except store.ManifestLocked as exc:
        print(str(exc), file=sys.stderr)
        return 2
    print(f"已写 {len(updates)} 行")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="python -m tools.chunk.manifest.writeback_manifest",
        description="高权限：把重跑后的四本账本文件哈希写回总账。不改 A11，不改 chunk_status。")
    scope = parser.add_mutually_exclusive_group(required=True)
    scope.add_argument("--corpus", action="append",
                       help="要点名的 corpus_id，可重复")
    scope.add_argument("--all", action="store_true",
                       help="回写总账里已有的全部 corpus_id，逐篇使用与 --corpus 相同的契约")
    modes = parser.add_mutually_exclusive_group()
    modes.add_argument("--dry-run", action="store_true", help="只打印指针差（默认）")
    modes.add_argument("--apply", action="store_true", help="写入总账")
    parser.add_argument("--chunk-root", help="chunk 目录，默认 chunk_config")
    args = parser.parse_args(argv)
    chunk_root = Path(args.chunk_root) if args.chunk_root else cc.chunk_root()
    if args.all:
        corpus_ids = [str(row["corpus_id"]) for row in store.read(store.default_path(chunk_root))]
    else:
        corpus_ids = list(args.corpus)
    return run(corpus_ids, chunk_root=chunk_root, apply=bool(args.apply))


if __name__ == "__main__":
    raise SystemExit(main())
