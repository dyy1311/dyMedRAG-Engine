"""collection 插口：--all / --collection / --layer 三选一。"""
from __future__ import annotations

import sqlite3

from tools.vector.index_recipe import SPARSE_TABLE_RE, IndexRecipeError, sparse_table

# 有向量/FTS5 表的层。L2/L3 不在此列。
_LAYER_PREFIX = {
    "L1": "medirag_l1_",
    "L4": "medirag_l4_",
    "L5": "medirag_l5_",
    "L6": "medirag_l6_",
}


class RetrievalScopeError(ValueError):
    """范围旗标冲突或 collection 不在库中。CLI 映射退出码 2。"""


def list_fts5_tables(conn: sqlite3.Connection) -> list[str]:
    """FTS5 主表名，排除 shadow 表，按名字排序。"""
    rows = conn.execute(
        "SELECT name FROM sqlite_master WHERE type='table' AND sql LIKE '%USING fts5%'"
    )
    names = []
    for (name,) in rows:
        if SPARSE_TABLE_RE.fullmatch(name):
            names.append(name)
    return sorted(names)


def resolve_scope(
    *,
    all_tables: bool = False,
    collections: list[str] | None = None,
    layers: list[str] | None = None,
    existing: set[str],
) -> list[str]:
    """把插口填成 registry 名单。名字必须已在 existing（磁盘 FTS5 主表）。"""
    n = sum([bool(all_tables), bool(collections), bool(layers)])
    if n > 1:
        raise RetrievalScopeError("范围旗标互斥：--all / --collection / --layer 只能选一项")
    if n == 0:
        raise RetrievalScopeError("范围旗标必选其一：--all 或 --collection 或 --layer")
    if all_tables:
        if not existing:
            raise RetrievalScopeError("稀疏库没有任何 FTS5 表")
        return sorted(existing)
    if collections:
        out: list[str] = []
        seen: set[str] = set()
        for name in collections:
            try:
                table = sparse_table(name)
            except IndexRecipeError as exc:
                raise RetrievalScopeError(str(exc)) from exc
            if table not in existing:
                raise RetrievalScopeError(f"collection 无表: {table}")
            if table not in seen:
                out.append(table)
                seen.add(table)
        return out
    out = []
    seen = set()
    for layer in layers or []:
        prefix = _LAYER_PREFIX.get(layer)
        if prefix is None:
            raise RetrievalScopeError(f"{layer} 没有向量/FTS5 表（L2/L3 走 fetch_safety，不进 N4）")
        found = sorted(n for n in existing if n.startswith(prefix))
        if not found:
            raise RetrievalScopeError(f"{layer} 在稀疏库中无表")
        for name in found:
            if name not in seen:
                out.append(name)
                seen.add(name)
    return out
