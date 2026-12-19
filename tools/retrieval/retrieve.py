"""N4：逐 collection 稀疏 MATCH + 稠密 search + RRF。跨表不比 BM25。"""
from __future__ import annotations

import sqlite3
from collections.abc import Callable
from typing import Any

from tools.retrieval.timing import measure
from tools.retrieval.query import match_expr, overlap_count, overlap_need, query_tokens
from tools.retrieval.rrf import fuse
from tools.vector.index_recipe import sparse_table

DenseSearch = Callable[[str, list[float], int, dict | None], list[dict]]


class RetrievalError(RuntimeError):
    """召回运行失败（越界、库缺行）。CLI 映射退出码 1。"""


def passes_license(row: dict, *, commercial: bool, policy: dict) -> bool:
    if not commercial:
        return True
    if str(row.get("license_status") or "") in (policy.get("exclude_status") or []):
        return False
    license_val = str(row.get("license") or "")
    return not any(sub in license_val for sub in (policy.get("commercial_excluded") or []))


def qdrant_filter(*, commercial: bool, policy: dict) -> dict | None:
    if not commercial:
        return None
    statuses = list(policy.get("exclude_status") or [])
    if not statuses:
        return None
    return {
        "must_not": [{"key": "license_status", "match": {"value": st}} for st in statuses]
    }


def _sparse_search(
    conn: sqlite3.Connection,
    registry: str,
    match: str,
    *,
    tokens: list[str],
    need: int,
    candidate_k: int,
    sparse_k: int,
    commercial: bool,
    policy: dict,
) -> list[dict]:
    table = sparse_table(registry)
    where = [f"{table} MATCH ?"]
    params: list[Any] = [match]
    if commercial:
        for st in policy.get("exclude_status") or []:
            where.append("license_status != ?")
            params.append(st)
        for sub in policy.get("commercial_excluded") or []:
            where.append("license NOT LIKE ?")
            params.append(f"%{sub}%")
    sql = (
        f"SELECT text_id, vector_id, layer, collection, source_type, reference_role, "
        f"license, license_status, corpus_id, year, content "
        f"FROM {table} WHERE {' AND '.join(where)} "
        f"ORDER BY bm25({table}) LIMIT ?"
    )
    params.append(candidate_k)
    rows = []
    for rec in conn.execute(sql, params):
        if overlap_count(tokens, rec[10]) < need:
            continue
        rows.append(
            {
                "text_id": rec[0],
                "vector_id": rec[1],
                "layer": rec[2],
                "collection": rec[3],
                "source_type": rec[4],
                "reference_role": rec[5],
                "license": rec[6],
                "license_status": rec[7],
                "corpus_id": rec[8],
                "year": rec[9],
            }
        )
        if len(rows) >= sparse_k:
            break
    return rows


def _check_row(row: dict, registry: str) -> None:
    if row.get("collection") != registry:
        raise RetrievalError(
            f"命中 collection={row.get('collection')!r} 越界，期望 {registry}"
        )


def _merge(registry: str, sparse_rows: list[dict], dense_rows: list[dict], *, rrf_k: int, topk: int) -> list[dict]:
    for row in sparse_rows:
        _check_row(row, registry)
    kept_dense = []
    for row in dense_rows:
        _check_row(row, registry)
        kept_dense.append(row)
    fused = fuse(
        [r["text_id"] for r in sparse_rows],
        [r["text_id"] for r in kept_dense],
        k=rrf_k,
    )
    by_s = {r["text_id"]: r for r in sparse_rows}
    by_d = {r["text_id"]: r for r in kept_dense}
    hits = []
    for item in fused[:topk]:
        src = by_s.get(item.text_id) or by_d[item.text_id]
        hits.append(
            {
                "text_id": item.text_id,
                "vector_id": src["vector_id"],
                "corpus_id": src["corpus_id"],
                "collection": src["collection"],
                "layer": src["layer"],
                "source_type": src["source_type"],
                "reference_role": src["reference_role"],
                "license": src["license"],
                "license_status": src["license_status"],
                "year": src.get("year"),
                "rank_dense": item.rank_dense,
                "rank_sparse": item.rank_sparse,
                "rrf": item.rrf,
            }
        )
    return hits


def _project_hit(row: dict, *, rank_dense: int | None, rank_sparse: int | None, rrf: float | None) -> dict:
    return {
        "text_id": row["text_id"],
        "vector_id": row["vector_id"],
        "corpus_id": row["corpus_id"],
        "collection": row["collection"],
        "layer": row["layer"],
        "source_type": row["source_type"],
        "reference_role": row["reference_role"],
        "license": row["license"],
        "license_status": row["license_status"],
        "year": row.get("year"),
        "rank_dense": rank_dense,
        "rank_sparse": rank_sparse,
        "rrf": rrf,
    }


@measure("retrieve")
def retrieve(
    query: str,
    collections: list[str],
    *,
    sparse_conn: sqlite3.Connection,
    dense_search: DenseSearch,
    query_vector: list[float],
    stopwords: set[str],
    candidate_k: int,
    topk: int,
    rrf_k: int,
    commercial: bool,
    license_policy: dict,
    sparse_k: int = 10,
    min_should_match: int = 2,
) -> dict[str, list[dict]]:
    """按 collections 顺序返回每表融合结果。跨表不重排。"""
    tokens = query_tokens(query, stopwords)
    match = match_expr(tokens)
    need = overlap_need(len(tokens), min_should_match)
    filt = qdrant_filter(commercial=commercial, policy=license_policy)
    grouped: dict[str, list[dict]] = {}
    for registry in collections:
        sparse_rows = _sparse_search(
            sparse_conn,
            registry,
            match,
            tokens=tokens,
            need=need,
            candidate_k=candidate_k,
            sparse_k=sparse_k,
            commercial=commercial,
            policy=license_policy,
        )
        dense_raw = dense_search(registry, query_vector, candidate_k, filt)
        dense_rows = [
            row
            for row in dense_raw
            if passes_license(row, commercial=commercial, policy=license_policy)
        ]
        grouped[registry] = _merge(
            registry, sparse_rows, dense_rows, rrf_k=rrf_k, topk=topk
        )
    return grouped


def retrieve_sparse(
    query: str,
    collections: list[str],
    *,
    sparse_conn: sqlite3.Connection,
    stopwords: set[str],
    candidate_k: int,
    topk: int,
    commercial: bool,
    license_policy: dict,
    sparse_k: int = 10,
    min_should_match: int = 2,
) -> dict[str, list[dict]]:
    """只走 FTS5 BM25。不调稠密、不 RRF。"""
    tokens = query_tokens(query, stopwords)
    match = match_expr(tokens)
    need = overlap_need(len(tokens), min_should_match)
    take = min(topk, sparse_k)
    grouped: dict[str, list[dict]] = {}
    for registry in collections:
        sparse_rows = _sparse_search(
            sparse_conn,
            registry,
            match,
            tokens=tokens,
            need=need,
            candidate_k=candidate_k,
            sparse_k=take,
            commercial=commercial,
            policy=license_policy,
        )
        hits = []
        for i, row in enumerate(sparse_rows[:topk], start=1):
            _check_row(row, registry)
            hits.append(_project_hit(row, rank_dense=None, rank_sparse=i, rrf=None))
        grouped[registry] = hits
    return grouped


def retrieve_dense(
    collections: list[str],
    *,
    dense_search: DenseSearch,
    query_vector: list[float],
    candidate_k: int,
    topk: int,
    commercial: bool,
    license_policy: dict,
) -> dict[str, list[dict]]:
    """只走 Qdrant 向量。不调稀疏、不 RRF。"""
    filt = qdrant_filter(commercial=commercial, policy=license_policy)
    grouped: dict[str, list[dict]] = {}
    for registry in collections:
        dense_raw = dense_search(registry, query_vector, candidate_k, filt)
        dense_rows = [
            row
            for row in dense_raw
            if passes_license(row, commercial=commercial, policy=license_policy)
        ]
        hits = []
        for i, row in enumerate(dense_rows[:topk], start=1):
            _check_row(row, registry)
            hits.append(_project_hit(row, rank_dense=i, rank_sparse=None, rrf=None))
        grouped[registry] = hits
    return grouped
