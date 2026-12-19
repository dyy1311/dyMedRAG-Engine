#!/usr/bin/env python3
"""ledger_L5_L6.py — A13（`chunk/manifest.jsonl`）安全记账：备份 → 受控写 → A1/A2/A3 → 回滚。

A13 为 L1–L6 共用总账，L1/L4 已建立全链路哈希追溯且重跑代价极高，故本模块强制：

1. **写前备份**：`chunk/archive/ledger_backup/{run_id}/` 下 `manifest.jsonl`（逐字节）+
   `manifest.sha256` + `rows.sha256`（`{corpus_id: sha256(行)}` 行级指纹）。
2. **受控写入**：`store.write(expected_rows=旧行数)` —— 加锁、行数校验、原子替换；
   合并只做「按 corpus_id 替换/追加」，不按组截断。
3. **A1 非文献行零变更**：`layer ∉ {L5, L6}` 的行按 corpus_id 行指纹必须全等。
4. **A2 变更集合受控**：新增/删除/改写的 corpus_id ⊆ 本批 `scope_ids`，行数守恒。
5. **A3 产物校验**：A13 中 L5/L6 行的 `blocks_path` 存在、`a11_sha256` 与文件一致。
6. **失败回滚**：任一断言失败 → 用备份逐字节恢复 → 抛 `LedgerError`。

退出码（CLI）：0 通过 / 1 断言或校验失败 / 2 用法错误。
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import sys
from pathlib import Path

from tools.chunk import config as cc
from tools.chunk.manifest import store
from tools.chunk.qa import pipeline as pl

LAYERS = ("L5", "L6")


class LedgerError(RuntimeError):
    """记账断言失败（已回滚）。"""


def _canon(row: dict) -> str:
    return json.dumps(row, ensure_ascii=False, sort_keys=True)


def row_sha(row: dict) -> str:
    return hashlib.sha256(_canon(row).encode("utf-8")).hexdigest()


def _fingerprints(rows: list[dict]) -> dict[str, str]:
    return {str(r["corpus_id"]): row_sha(r) for r in rows}


def check_collateral(before: list[dict], after: list[dict],
                     scope_ids: set[str]) -> None:
    """A1 + A2（写前预检，写后复用同一函数复核）。"""
    before_fp = _fingerprints(before)
    after_fp = _fingerprints(after)
    for cid, fp in before_fp.items():
        if str(cid).startswith(("L5-", "L6-")):
            continue
        if after_fp.get(cid) != fp:
            raise LedgerError(f"A1 失败：非文献行被改动 corpus_id={cid}")
    for cid in set(after_fp) - set(before_fp):
        if cid not in scope_ids:
            raise LedgerError(f"A2 失败：越界新增 corpus_id={cid}")
    for cid in set(before_fp) - set(after_fp):
        if cid not in scope_ids:
            raise LedgerError(f"A2 失败：越界删除 corpus_id={cid}")
    for cid in set(before_fp) & set(after_fp):
        if before_fp[cid] != after_fp[cid] and cid not in scope_ids:
            raise LedgerError(f"A2 失败：越界改写 corpus_id={cid}")
    added = len(set(after_fp) - set(before_fp))
    removed = len(set(before_fp) - set(after_fp))
    if len(before) != len(after) - added + removed:
        raise LedgerError("A2 失败：行数不守恒")


def backup(chunk_root: Path, run_id: str) -> Path:
    """备份三件套；同 run_id 目录复用（幂等）。"""
    path = store.default_path(Path(chunk_root))
    target = Path(chunk_root) / "archive" / "ledger_backup" / run_id
    target.mkdir(parents=True, exist_ok=True)
    data = path.read_bytes() if path.exists() else b""
    (target / "manifest.jsonl").write_bytes(data)
    (target / "manifest.sha256").write_text(
        hashlib.sha256(data).hexdigest() + "  manifest.jsonl\n", encoding="utf-8")
    rows = store.read(path)
    (target / "rows.sha256").write_text(
        "".join(f"{cid}\t{fp}\n" for cid, fp in sorted(_fingerprints(rows).items())),
        encoding="utf-8")
    return target


def _restore(path: Path, data: bytes) -> None:
    tmp = path.with_suffix(path.suffix + ".rollback")
    with tmp.open("wb") as handle:
        handle.write(data)
        handle.flush()
        os.fsync(handle.fileno())
    os.replace(tmp, path)


def verify(chunk_root: Path | None = None) -> list[str]:
    """A3：A13 中 L5/L6 行的产物校验（blocks_path 存在 + a11_sha256 一致）。"""
    root = Path(chunk_root) if chunk_root else Path(cc.dir("segment")).parent
    path = store.default_path(root)
    if not path.exists():
        return [f"缺 A13：{path}"]
    issues: list[str] = []
    for row in store.read(path):
        if str(row.get("layer")) not in LAYERS:
            continue
        cid = str(row.get("corpus_id"))
        rel = str(row.get("blocks_path") or "")
        if not rel:
            issues.append(f"{cid}: 缺 blocks_path")
            continue
        a11 = root / rel
        if not a11.exists():
            issues.append(f"{cid}: A11 不存在 {rel}")
            continue
        actual = hashlib.sha256(a11.read_bytes()).hexdigest()
        if actual != str(row.get("a11_sha256")):
            issues.append(f"{cid}: a11_sha256 失配（A13 {str(row.get('a11_sha256'))[:8]}"
                          f" ≠ 实际 {actual[:8]}）")
    return issues


def commit(rows: list[dict], *, chunk_root: Path, run_id: str,
           scope_ids: set[str]) -> dict:
    """受控记账：备份 → 合并 → A1/A2 → 写 → A3 → 复核；失败逐字节回滚。"""
    path = store.default_path(Path(chunk_root))
    before = store.read(path)
    before_bytes = path.read_bytes() if path.exists() else b""
    before_fp = _fingerprints(before)
    backup_dir = backup(Path(chunk_root), run_id)
    after = store.merge(before, rows)
    try:
        check_collateral(before, after, scope_ids)
        store.write(path, after, expected_rows=len(before))
        issues = verify(Path(chunk_root))
        if issues:
            raise LedgerError("A3 失败：" + "; ".join(issues[:3]))
        check_collateral(before, store.read(path), scope_ids)
    except Exception as exc:                      # noqa: BLE001  （统一回滚后重抛）
        if before_bytes:
            _restore(path, before_bytes)
        else:
            path.unlink(missing_ok=True)
        if isinstance(exc, LedgerError):
            raise
        raise LedgerError(f"记账失败已回滚：{exc}") from exc
    after_fp = _fingerprints(after)
    return {"rows": len(after), "backup_dir": backup_dir,
            "added": len([c for c in after_fp if c not in before_fp]),
            "updated": len([c for c in after_fp if c in before_fp])}


def rows_from_a11(scope, *, segment_dir: Path, chunk_root: Path,
                  status: str = "pending") -> tuple[list[dict], set[str]]:
    """按版本指针生成 A13 行。哈希只抄 hashchain，状态默认 pending。"""
    from tools.chunk.qa import hashchain as hc

    out: list[dict] = []
    ids: set[str] = set()
    previous = {str(row["corpus_id"]): row
                for row in store.read(store.default_path(chunk_root))}
    for doc in scope.to_process:
        a11 = pl.a11_path(doc, segment_dir)
        paths = pl.ledger_paths(doc, segment_dir)
        hashes = hc.pointers(a11, paths, chunk_root=chunk_root, corpus_id=doc.corpus_id)
        out.append(pl.build_manifest_row(
            doc, segment_dir=segment_dir, chunk_root=chunk_root, status=status,
            hashes=hashes, previous=previous.get(doc.corpus_id)))
        ids.add(doc.corpus_id)
    return out, ids


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="python -m tools.chunk.L5_6.ledger_L5_L6",
                                description="A13 安全记账：备份 → 写 → A1/A2/A3 → 回滚")
    g = p.add_mutually_exclusive_group()
    g.add_argument("--corpus")
    g.add_argument("--group")
    g.add_argument("--new-only", action="store_true")
    g.add_argument("--changed-only", action="store_true")
    g.add_argument("--all", dest="all_docs", action="store_true")
    mode = p.add_mutually_exclusive_group()
    mode.add_argument("--dry-run", action="store_true", help="只生成行并预检（默认）")
    mode.add_argument("--apply", action="store_true", help="写 A13")
    mode.add_argument("--verify", action="store_true", help="只读校验 A3")
    p.add_argument("--limit", type=int, help="只处理前 N 篇")
    p.add_argument("--layer", choices=LAYERS, action="append")
    p.add_argument("--segment-dir")
    p.add_argument("--root")
    p.add_argument("--manifest")
    return p


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    from tools.chunk.L5_6 import scope_L5_L6 as sc
    from tools.chunk.qa import lifecycle as lc

    seg_dir = Path(args.segment_dir) if args.segment_dir else cc.dir("segment")
    chunk_root = Path(seg_dir).parent
    if args.verify:
        issues = verify(chunk_root)
        for msg in issues[:10]:
            print(f"[verify] {msg}", file=sys.stderr)
        print(f"[verify] L5/L6 行校验：{'通过' if not issues else str(len(issues)) + ' 项异常'}")
        return 1 if issues else 0
    try:
        scope = sc.resolve(corpus=args.corpus, group=args.group, new_only=args.new_only,
                           changed_only=args.changed_only, all_docs=args.all_docs,
                           ingest_root=Path(args.root) if args.root else None,
                           manifest_path=Path(args.manifest) if args.manifest else None,
                           chunk_root=chunk_root,
                           chunk_rows=store.read(store.default_path(chunk_root)),
                           layers=tuple(args.layer or LAYERS))
    except sc.ScopeError as exc:
        print(f"[usage] {exc}", file=sys.stderr)
        return 2
    print(sc.format_plan(scope, limit=3))
    run_id = lc.run_id()
    rows, ids = rows_from_a11(scope, segment_dir=seg_dir, chunk_root=chunk_root)
    if not args.apply:
        print(f"[dry-run] 准备写 {len(rows)} 行（run_id={run_id}）")
        return 0
    try:
        out = commit(rows, chunk_root=chunk_root, run_id=run_id, scope_ids=ids)
    except LedgerError as exc:
        print(f"[fail] {exc}", file=sys.stderr)
        return 1
    print(f"[apply] {out['rows']} 行（新增 {out['added']} / 更新 {out['updated']}）"
          f" / 备份 {out['backup_dir']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
