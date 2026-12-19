"""text_id → vector/text jsonl 正文。找不到不编造。"""
from __future__ import annotations

import sqlite3
from pathlib import Path
from typing import Any, Sequence

from tools.retrieval.offsets import selected
from tools.retrieval.timing import measure
from tools.vector.index_recipe import SPARSE_TABLE_RE
from tools.vector.scope import read_jsonl
from tools.vector.structure import retrieval_text


class JoinError(RuntimeError):
    """正文缺失。"""


def _manifest_index(repo: Path) -> dict[str, dict]:
    path = repo / "vector" / "manifest.jsonl"
    return {r["corpus_id"]: r for r in read_jsonl(path) if r.get("corpus_id")}


def _corpus_chunks(
    repo: Path,
    corpus_id: str,
    index: dict[str, dict],
    cache: dict[str, dict[str, dict]],
) -> dict[str, dict]:
    if corpus_id in cache:
        return cache[corpus_id]
    rec = index.get(corpus_id)
    if rec is None:
        raise JoinError(f"vector/manifest 无 {corpus_id}")
    rows = read_jsonl(repo / "vector" / rec["text_path"])
    cache[corpus_id] = {
        str(r["text_id"]): r
        for r in rows
        if r.get("record_type") == "text_chunk" and r.get("text_id")
    }
    return cache[corpus_id]


@measure("join_hits")
def join_hits(hits: list[dict], *, repo: Path) -> list[dict]:
    """按 corpus_id 打开切片 jsonl，补 chunk_title / text。缺行则该条失败。"""
    index = _manifest_index(repo)
    cache: dict[str, dict[str, dict]] = {}
    fast = selected(repo, index, [str(hit.get("text_id") or "") for hit in hits])
    out: list[dict] = []
    for hit in hits:
        cid = str(hit.get("corpus_id") or "")
        tid = str(hit.get("text_id") or "")
        if fast is None:
            row = _corpus_chunks(repo, cid, index, cache).get(tid)
        else:
            row = fast[0][tid]
            if row["corpus_id"] != cid or row.get("record_type") != "text_chunk":
                raise JoinError(f"{cid} 缺正文 text_id={tid}")
        if row is None:
            raise JoinError(f"{cid} 缺正文 text_id={tid}")
        item = dict(hit)
        item["chunk_title"] = str(row.get("chunk_title") or "")
        item["text"] = str(row.get("text") or "")
        item["unit_id"] = str(row.get("unit_id") or "")
        out.append(item)
    return out


def locate_text_ids(
    text_ids: list[str],
    *,
    conn: sqlite3.Connection,
    tables: Sequence[str],
) -> dict[str, str]:
    """FTS5 倒查 text_id → corpus_id。未命中的不进字典。"""
    remaining = [str(t) for t in text_ids]
    found: dict[str, str] = {}
    for table in tables:
        if not remaining:
            break
        if not SPARSE_TABLE_RE.fullmatch(str(table)):
            raise JoinError(f"非法表名 {table}")
        marks = ",".join("?" * len(remaining))
        rows = conn.execute(
            f"SELECT text_id, corpus_id FROM {table} WHERE text_id IN ({marks})",
            remaining,
        ).fetchall()
        for tid, cid in rows:
            key = str(tid)
            if key not in found:
                found[key] = str(cid)
        remaining = [t for t in remaining if t not in found]
    return found


def _trace_row(row: dict[str, Any]) -> dict[str, Any]:
    return {
        "text_id": str(row.get("text_id") or ""),
        "corpus_id": str(row.get("corpus_id") or ""),
        "unit_id": str(row.get("unit_id") or ""),
        "collection": str(row.get("collection") or ""),
        "layer": str(row.get("layer") or ""),
        "work_title": str(row.get("work_title") or ""),
        "source_path": str(row.get("source_path") or ""),
        "line_start": row.get("line_start"),
        "line_end": row.get("line_end"),
        "chunk_index": row.get("chunk_index"),
        "chunk_title": str(row.get("chunk_title") or ""),
        "text": str(row.get("text") or ""),
        "retrieval_text": retrieval_text(row),
    }


def fetch_texts(
    text_ids: list[str],
    *,
    repo: Path,
    conn: sqlite3.Connection,
    tables: Sequence[str],
) -> list[dict[str, Any]]:
    """text_id 倒查切片原文与 ingest 行号。顺序与入参一致。"""
    ids = [str(x).strip() for x in text_ids]
    if not ids or any(not x for x in ids):
        raise JoinError("text_id 为空")
    located = locate_text_ids(ids, conn=conn, tables=tables)
    missing = [t for t in ids if t not in located]
    if missing:
        raise JoinError(f"未知 text_id {missing}")
    index = _manifest_index(repo)
    cache: dict[str, dict[str, dict]] = {}
    out: list[dict[str, Any]] = []
    for tid in ids:
        cid = located[tid]
        row = _corpus_chunks(repo, cid, index, cache).get(tid)
        if row is None:
            raise JoinError(f"{cid} 缺正文 text_id={tid}")
        out.append(_trace_row(row))
    return out
