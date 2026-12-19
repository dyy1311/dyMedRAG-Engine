"""单 collection 内 RRF。禁止用本模块比较跨表 BM25。"""
from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class RankedHit:
    text_id: str
    rank_sparse: int | None
    rank_dense: int | None
    rrf: float


def fuse(sparse_ids: list[str], dense_ids: list[str], *, k: int = 60) -> list[RankedHit]:
    """两腿 text_id 序列（已按该腿相关性排好，下标 0 = rank 1）。并集去重，RRF 降序。"""
    sparse_rank = {tid: i + 1 for i, tid in enumerate(sparse_ids)}
    dense_rank = {tid: i + 1 for i, tid in enumerate(dense_ids)}
    ids = list(dict.fromkeys([*sparse_ids, *dense_ids]))
    hits: list[RankedHit] = []
    for tid in ids:
        rs = sparse_rank.get(tid)
        rd = dense_rank.get(tid)
        score = 0.0
        if rs is not None:
            score += 1.0 / (k + rs)
        if rd is not None:
            score += 1.0 / (k + rd)
        hits.append(RankedHit(text_id=tid, rank_sparse=rs, rank_dense=rd, rrf=score))
    hits.sort(key=lambda h: (-h.rrf, h.text_id))
    return hits
