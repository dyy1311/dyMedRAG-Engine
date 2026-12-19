#!/usr/bin/env python3
"""N4 混合召回 CLI。只读；无 --apply。collection 是路由插口。"""
from __future__ import annotations

import argparse
import sqlite3
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from tools.retrieval.config import (  # noqa: E402
    fusion_k,
    index_id as cfg_index_id,
    license_policy,
    load_rag,
    retrieval_params,
    stopword_path,
    terms_paths,
)
from tools.retrieval.join import JoinError, join_hits  # noqa: E402
from tools.retrieval.rerank import rerank_joined  # noqa: E402
from tools.runtime.rerank import RerankError  # noqa: E402
from tools.retrieval.query import QueryError, RetrievalConfigError, load_stopwords  # noqa: E402
from tools.retrieval.retrieve import RetrievalError, retrieve  # noqa: E402
from tools.retrieval.terms import align_query, load_glossaries  # noqa: E402
from tools.retrieval.scope import RetrievalScopeError, list_fts5_tables, resolve_scope  # noqa: E402
from tools.vector.embed import EmbedError, embed_texts  # noqa: E402
from tools.vector.index_recipe import physical_collection, sparse_db_rel  # noqa: E402
from tools.vector.store import QdrantHttp, StoreError  # noqa: E402
from tools.wiki.hang import attach_hangs, format_hang_path, wiki_hang_config  # noqa: E402
from tools.wiki.store import WikiError  # noqa: E402


def _preview(text: str, n: int = 300) -> str:
    flat = " ".join(text.split())
    if len(flat) <= n:
        return flat
    return flat[:n] + "..."


def _point_to_row(point: dict) -> dict:
    payload = point.get("payload") or {}
    return {
        "text_id": payload.get("text_id"),
        "vector_id": str(point.get("id") or payload.get("vector_id") or ""),
        "corpus_id": payload.get("corpus_id"),
        "collection": payload.get("collection"),
        "layer": payload.get("layer"),
        "source_type": payload.get("source_type"),
        "reference_role": payload.get("reference_role"),
        "license": payload.get("license"),
        "license_status": payload.get("license_status"),
        "year": payload.get("year"),
    }


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        description=(
            "N4 混合召回。范围互斥：--all / --collection / --layer。"
            "每表内 BM25+向量+RRF k=60；跨表不比 BM25。默认不过滤 license。"
        )
    )
    scope = p.add_mutually_exclusive_group(required=True)
    scope.add_argument("--all", action="store_true", help="磁盘上已有的 FTS5 主表")
    scope.add_argument(
        "--collection",
        action="append",
        metavar="NAME",
        help="registry 名，可重复；必须库中有表",
    )
    scope.add_argument(
        "--layer",
        action="append",
        metavar="L*",
        help="展开为该层已有物理表，可重复；L2/L3 非法",
    )
    p.add_argument("--query", action="append", required=True, help="查询文本，可重复")
    p.add_argument("--topk", type=int, default=None, help="每 collection 融合后条数")
    p.add_argument("--candidate-k", type=int, default=None, dest="candidate_k")
    p.add_argument(
        "--license",
        choices=("commercial",),
        default=None,
        help="commercial 才排除 demo/NC/ND；默认不加",
    )
    p.add_argument(
        "--hang-divisor",
        type=int,
        default=None,
        dest="hang_divisor",
        help="覆盖 rag_config.wiki.hang_divisor",
    )
    p.add_argument(
        "--rerank",
        choices=("on", "off"),
        default=None,
        help="覆盖 rag_config.retrieval.rerank.enabled。缺省用 yaml",
    )
    p.add_argument("--repo", type=Path, default=None, help=argparse.SUPPRESS)
    return p


def _print_groups(
    query: str,
    collections: list[str],
    groups: dict,
    *,
    topk: int,
    license_mode: str,
    aligned: str | None = None,
) -> int:
    total = 0
    empty = 0
    print(f"[probe] collections={','.join(collections)} topk={topk} license={license_mode}")
    print(f"  query  {query}")
    if aligned and aligned != query:
        print(f"  aligned {aligned}")
    for name in collections:
        hits = groups.get(name) or []
        print(f"  collection {name}")
        if not hits:
            print("    hits=0")
            empty += 1
            continue
        for i, hit in enumerate(hits, start=1):
            total += 1
            rd = hit.get("rank_dense")
            rs = hit.get("rank_sparse")
            rrf = hit.get("rrf")
            rrf_s = f"{rrf:.4f}" if isinstance(rrf, (int, float)) else str(rrf)
            rk = hit.get("rerank")
            rerank_s = f"  rerank={rk:.4f}" if isinstance(rk, (int, float)) else ""
            print(
                f"    {i}  rrf={rrf_s}  dense={rd}  sparse={rs}{rerank_s}  "
                f"{hit.get('layer')}  {name}"
            )
            print(f"       text_id={hit.get('text_id')}  title={hit.get('chunk_title')}")
            print(f"       preview={_preview(str(hit.get('text') or ''))}")
            hang = hit.get("hang")
            if hang:
                path = format_hang_path(hang.get("chain") or [])
                if path:
                    print(f"       hang={path}")
    print(f"[probe] hits={total} empty_collections={empty}")
    return total


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    repo = args.repo or ROOT
    try:
        rag = load_rag(repo)
        sw = load_stopwords(stopword_path(repo, rag))
        tables = load_glossaries(terms_paths(repo, rag))
        default_k, default_topk, sparse_k, min_should_match = retrieval_params(rag)
        candidate_k = args.candidate_k or default_k
        topk = args.topk or default_topk
        if candidate_k < 1 or topk < 1 or sparse_k < 1 or min_should_match < 1:
            print("[usage] candidate_k / topk / sparse_k / min_should_match 必须 >= 1", file=sys.stderr)
            return 2
        rrf_k = fusion_k(rag)
        iid = cfg_index_id(rag)
        policy = license_policy(rag)
        commercial = args.license == "commercial"
        db_path = repo / sparse_db_rel(iid)
        if not db_path.is_file():
            print(f"probe 失败: 缺少 sparse.sqlite: {db_path}", file=sys.stderr)
            return 1
        conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
        try:
            existing = set(list_fts5_tables(conn))
            names = resolve_scope(
                all_tables=args.all,
                collections=args.collection,
                layers=args.layer,
                existing=existing,
            )
            client = QdrantHttp(repo=repo)
            client.health()

            def dense_search(registry, vector, limit, payload_filter):
                phys = physical_collection(iid, registry)
                points = client.search(
                    phys, vector, limit=limit, payload_filter=payload_filter
                )
                rows = []
                for point in points:
                    row = _point_to_row(point)
                    if not row.get("text_id"):
                        raise RetrievalError(f"{phys} 命中缺 text_id")
                    rows.append(row)
                return rows

            aligned_queries = [align_query(q, tables) for q in args.query]
            qvecs = embed_texts(aligned_queries, repo=repo)
            license_mode = args.license or "default"
            for query, aligned, qvec in zip(args.query, aligned_queries, qvecs):
                groups = retrieve(
                    aligned,
                    names,
                    sparse_conn=conn,
                    dense_search=dense_search,
                    query_vector=qvec,
                    stopwords=sw,
                    candidate_k=candidate_k,
                    topk=topk,
                    rrf_k=rrf_k,
                    commercial=commercial,
                    license_policy=policy,
                    sparse_k=sparse_k,
                    min_should_match=min_should_match,
                )
                joined = {}
                for name, hits in groups.items():
                    joined[name] = join_hits(hits, repo=repo) if hits else []
                rerank_on = None if args.rerank is None else args.rerank == "on"
                joined = rerank_joined(
                    joined, query, repo=repo, enabled=rerank_on
                )
                hang_mode, hang_divisor = wiki_hang_config(repo)
                if args.hang_divisor is not None:
                    hang_divisor = args.hang_divisor
                if hang_mode == "mandatory":
                    joined = attach_hangs(
                        joined,
                        hang_mode=hang_mode,
                        hang_divisor=hang_divisor,
                        repo=repo,
                    )
                _print_groups(
                    query, names, joined, topk=topk, license_mode=license_mode, aligned=aligned
                )
        finally:
            conn.close()
    except RetrievalScopeError as exc:
        print(f"[usage] {exc}", file=sys.stderr)
        return 2
    except RetrievalConfigError as exc:
        print(f"[usage] {exc}", file=sys.stderr)
        return 2
    except QueryError as exc:
        print(f"probe 失败: {exc}", file=sys.stderr)
        return 1
    except (RetrievalError, JoinError, RerankError, StoreError, EmbedError, WikiError, OSError, KeyError, ValueError) as exc:
        print(f"probe 失败: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
