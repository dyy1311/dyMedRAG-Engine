#!/usr/bin/env python3
"""archive_pool.py — 稠密库与稀疏库的归档池。

默认不激活。只有 rag_config.index.archive_pool 显式为 true，或本次命令带上
--dense-pool / --sparse-pool，才把向量写入归档池。未激活时调用 put 直接失败，
不把向量留在生产库里冒充已经归档。
"""
from __future__ import annotations

import shutil
import sqlite3
from pathlib import Path

import yaml

from tools.vector.index_recipe import sparse_table


class PoolInactive(RuntimeError):
    """归档池没打开。"""


def _flag(repo: Path, kind: str) -> bool:
    rag = yaml.safe_load((repo / "rag_config.yaml").read_text(encoding="utf-8"))
    pool = (rag.get("index") or {}).get("archive_pool") or {}
    return bool(pool.get(kind, False))


def dense_enabled(repo: Path, *, cli: bool) -> bool:
    return bool(cli) or _flag(repo, "dense")


def sparse_enabled(repo: Path, *, cli: bool) -> bool:
    return bool(cli) or _flag(repo, "sparse")


def put_dense_embed(repo: Path, *, corpus_id: str, embed_rel: str, enabled: bool) -> str:
    """把嵌入文件复制进稠密归档池。未激活则拒绝。"""
    if not enabled:
        raise PoolInactive("稠密归档池未激活")
    src = repo / "vector" / embed_rel
    if not src.exists():
        raise FileNotFoundError(f"嵌入文件不存在: {embed_rel}")
    dest = repo / "vector" / "archive" / "dense" / f"{corpus_id}.jsonl"
    dest.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(src, dest)
    return str(dest.relative_to(repo))


def put_sparse_rows(repo: Path, *, corpus_id: str, collection: str,
                    index_id: str, enabled: bool) -> str:
    """从生产 FTS5 读出该篇，写入归档库。未激活则拒绝。不删生产行。"""
    if not enabled:
        raise PoolInactive("稀疏归档池未激活")
    table = sparse_table(collection)
    src = repo / "vector" / "index" / index_id / "sparse.sqlite"
    if not src.exists():
        raise FileNotFoundError(f"稀疏库不存在: {src}")
    dest = repo / "vector" / "archive" / "sparse_pool.sqlite"
    dest.parent.mkdir(parents=True, exist_ok=True)
    with sqlite3.connect(src) as origin, sqlite3.connect(dest) as pool:
        cols = [row[1] for row in origin.execute(f"PRAGMA table_info({table})")]
        if "corpus_id" not in cols:
            raise RuntimeError(f"表 {table} 没有 corpus_id")
        quoted = ", ".join(cols)
        pool.execute(
            f"CREATE TABLE IF NOT EXISTS {table} ({', '.join(col + ' TEXT' for col in cols)})"
        )
        pool.execute(f"DELETE FROM {table} WHERE corpus_id = ?", (corpus_id,))
        rows = origin.execute(
            f"SELECT {quoted} FROM {table} WHERE corpus_id = ?", (corpus_id,)
        ).fetchall()
        if rows:
            marks = ", ".join("?" * len(cols))
            pool.executemany(f"INSERT INTO {table} ({quoted}) VALUES ({marks})", rows)
        pool.commit()
    return str(dest.relative_to(repo))
