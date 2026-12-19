#!/usr/bin/env python3
"""store.py — 总 manifest（`chunk/manifest.jsonl`）的唯一读写实现（0012 FR-16/FR-25）。

协议（spec §7.8）：
    lock(timeout 5s) → 读全量 → 改目标行/追加 → 按 corpus_id 排序
    → 写 .tmp → fsync → os.replace → unlock

纪律：
  - 禁止按组截断：未处理组的行必须原样保留；
  - 写入前做行数校验（并发丢失即中止）；
  - 拿不到锁抛 `ManifestLocked`（调用方以退出码 2 提示并发写）。
"""
from __future__ import annotations

import fcntl
import hashlib
import json
import os
import time
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterable

Row = dict[str, Any]
LOCK_TIMEOUT_S = 5.0


class ManifestLocked(RuntimeError):
    """另一进程持有 manifest 锁（退出码 2）。"""


class ManifestConflict(RuntimeError):
    """写入前行数校验失败（并发修改）。"""


def default_path(chunk_root: Path | None = None) -> Path:
    """`chunk/manifest.jsonl`（0012 起不再使用 `chunk/manifests/chunk_manifest.jsonl`）。"""
    if chunk_root is not None:
        return Path(chunk_root) / "manifest.jsonl"
    from tools.chunk import config as cc
    return cc.chunk_root() / "manifest.jsonl"


def legacy_path(chunk_root: Path) -> Path:
    return Path(chunk_root) / "manifests" / "chunk_manifest.jsonl"


def read(path: Path | None = None) -> list[Row]:
    """读全量；文件不存在返回空表。"""
    target = Path(path) if path else default_path()
    if not target.exists():
        return []
    rows: list[Row] = []
    for lineno, line in enumerate(target.read_text(encoding="utf-8").splitlines(), start=1):
        if not line.strip():
            continue
        try:
            rows.append(json.loads(line))
        except json.JSONDecodeError as exc:
            raise ManifestConflict(f"manifest 非法 JSON: {target}:{lineno} ({exc})") from exc
    return rows


def sha256_file(path: Path) -> str:
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def relative(path: Path, chunk_root: Path) -> str:
    """台账路径统一存相对 `chunk/` 的形式。"""
    return Path(path).resolve().relative_to(Path(chunk_root).resolve()).as_posix()


def ledger_refs(corpus_id: str, paths: Iterable[Path], *, chunk_root: Path) -> list[Row]:
    """四张台账的 manifest 引用：`{ledger_id, sha256, path}`（缺文件不登记）。"""
    refs: list[Row] = []
    for path in paths:
        path = Path(path)
        if not path.exists():
            continue
        stage = path.name.split(".")[-2]
        refs.append({"ledger_id": f"{corpus_id}:{stage}",
                     "sha256": sha256_file(path),
                     "path": relative(path, chunk_root)})
    return sorted(refs, key=lambda item: item["ledger_id"])


@contextmanager
def locked(path: Path | None = None, *, timeout_s: float = LOCK_TIMEOUT_S):
    """排他锁（`chunk/.manifest.lock`）；超时抛 ManifestLocked。"""
    target = Path(path) if path else default_path()
    target.parent.mkdir(parents=True, exist_ok=True)
    lock_path = target.parent / ".manifest.lock"
    handle = lock_path.open("a+")
    deadline = time.monotonic() + timeout_s
    try:
        while True:
            try:
                fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except BlockingIOError:
                if time.monotonic() >= deadline:
                    raise ManifestLocked(
                        f"另一进程正在记账（{lock_path}，等待 {timeout_s}s 超时）") from None
                time.sleep(0.05)
        yield
    finally:
        try:
            fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
        finally:
            handle.close()


def merge(existing: Iterable[Row], updates: Iterable[Row], *,
          drop: Iterable[str] = ()) -> list[Row]:
    """合并为按 corpus_id 排序的全量表（未处理行原样保留）。"""
    merged: dict[str, Row] = {str(r["corpus_id"]): r for r in existing}
    for cid in drop:
        merged.pop(str(cid), None)
    for row in updates:
        merged[str(row["corpus_id"])] = row
    return sorted(merged.values(), key=lambda r: str(r["corpus_id"]))


def write(path: Path | None = None, rows: list[Row] | None = None, *,
          expected_rows: int | None = None,
          timeout_s: float = LOCK_TIMEOUT_S) -> None:
    """加锁写入：行数校验 + 原子替换。"""
    target = Path(path) if path else default_path()
    rows = list(rows or [])
    ids = [str(row["corpus_id"]) for row in rows]
    if len(ids) != len(set(ids)):
        raise ManifestConflict("manifest 出现重复 corpus_id，拒绝写入")
    with locked(target, timeout_s=timeout_s):
        current = read(target)
        if expected_rows is not None and len(current) != expected_rows:
            raise ManifestConflict(
                f"行数校验失败：磁盘 {len(current)} 行 ≠ 预期 {expected_rows} 行（疑似并发写）")
        tmp = target.with_suffix(target.suffix + ".tmp")
        with tmp.open("w", encoding="utf-8", newline="\n") as handle:
            for row in sorted(rows, key=lambda r: str(r["corpus_id"])):
                handle.write(json.dumps(row, ensure_ascii=False) + "\n")
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp, target)


def check_layout(chunk_root: Path) -> str | None:
    """D-10：只认 `chunk/manifest.jsonl`；仅存在旧 `manifests/chunk_manifest.jsonl` 时拒绝。"""
    if not default_path(chunk_root).exists() and legacy_path(chunk_root).exists():
        return ("检测到旧版 manifest（chunk/manifests/chunk_manifest.jsonl）；"
                "0012 只认 chunk/manifest.jsonl，请先按迁移批次归档并重建")
    return None
