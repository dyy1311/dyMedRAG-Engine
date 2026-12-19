#!/usr/bin/env python3
"""probe — 小召回：查询走 B1 嵌入，对指定篇的 jsonl 穷举余弦。

不写盘、不进 Qdrant、不重排、不走 wiki/0003。点与正文按 text_id join。
向量已 L2，余弦 = 点积。
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from tools.vector.embed import EmbedError, embed_texts  # noqa: E402
from tools.vector.scope import (  # noqa: E402
    default_embed_manifest,
    default_vector_manifest,
    read_jsonl,
)


class ProbeError(RuntimeError):
    """探针范围或 join 失败。"""


def load_pool(corpus_ids: list[str], repo: Path) -> tuple[list[dict], list[list[float]]]:
    """按 embed 账本装入向量，用切片 jsonl 补 chunk_title/text。"""
    embed_rows = {
        r["corpus_id"]: r for r in read_jsonl(default_embed_manifest(repo)) if r.get("corpus_id")
    }
    slice_rows = {
        r["corpus_id"]: r for r in read_jsonl(default_vector_manifest(repo)) if r.get("corpus_id")
    }
    vector_root = repo / "vector"
    records: list[dict] = []
    vecs: list[list[float]] = []
    for cid in corpus_ids:
        if cid not in embed_rows:
            raise ProbeError(f"未在 embed_manifest 登记: {cid}")
        if cid not in slice_rows:
            raise ProbeError(f"未在 vector/manifest 登记: {cid}")
        er = embed_rows[cid]
        sr = slice_rows[cid]
        points = read_jsonl(vector_root / er["embed_path"])
        texts = {}
        for row in read_jsonl(vector_root / sr["text_path"]):
            if row.get("record_type") == "text_chunk":
                texts[row["text_id"]] = row
        for point in points:
            tid = str(point.get("text_id") or "")
            if tid not in texts:
                raise ProbeError(f"{cid} 缺切片正文 text_id={tid}")
            chunk = texts[tid]
            records.append(
                {
                    "corpus_id": cid,
                    "layer": point.get("layer") or sr["layer"],
                    "collection": point.get("collection"),
                    "text_id": tid,
                    "chunk_title": str(chunk.get("chunk_title") or ""),
                    "text": str(chunk.get("text") or ""),
                }
            )
            vecs.append(list(point["embedding"]))
    if not records:
        raise ProbeError("池为空")
    return records, vecs


def rank(vecs: list[list[float]], query: list[float], topk: int) -> list[tuple[int, float]]:
    """点积降序，返回 (下标, 分数)。"""
    scores = [sum(a * b for a, b in zip(row, query)) for row in vecs]
    order = sorted(range(len(scores)), key=scores.__getitem__, reverse=True)
    return [(i, scores[i]) for i in order[:topk]]


def _preview(text: str, n: int) -> str:
    flat = " ".join(text.split())
    if len(flat) <= n:
        return flat
    return flat[:n] + "..."


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        description="小召回探针：B1 嵌入查询 + jsonl 穷举。不写盘、不建库。"
    )
    p.add_argument("--query", action="append", required=True, help="查询文本，可重复")
    p.add_argument(
        "--corpus",
        action="append",
        required=True,
        metavar="ID",
        help="候选篇 corpus_id，可重复；只在这些篇里搜",
    )
    p.add_argument("--topk", type=int, default=5, help="每条查询返回条数，默认 5")
    p.add_argument("--preview", type=int, default=180, help="正文预览字符数")
    p.add_argument("--slot", default="embedding")
    p.add_argument("--repo", type=Path, default=None, help=argparse.SUPPRESS)
    return p


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    if args.topk < 1:
        print("[usage] --topk 必须 >= 1", file=sys.stderr)
        return 2
    repo = args.repo or ROOT
    try:
        records, vecs = load_pool(args.corpus, repo)
        qvecs = embed_texts(args.query, slot=args.slot, repo=repo)
    except (ProbeError, EmbedError, OSError, KeyError, ValueError) as exc:
        print(f"probe 失败: {exc}", file=sys.stderr)
        return 1
    print(f"[pool] docs={len(args.corpus)} vectors={len(records)} queries={len(args.query)}")
    for qi, (query, qvec) in enumerate(zip(args.query, qvecs)):
        print(f"\n== query {qi} == {query}")
        for rank_i, (idx, score) in enumerate(rank(vecs, qvec, args.topk), start=1):
            row = records[idx]
            print(
                f"  [{rank_i}] {score:.4f}  {row['layer']}  {row['corpus_id']}"
            )
            print(f"      title  {row['chunk_title']}")
            print(f"      text   {_preview(row['text'], args.preview)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
