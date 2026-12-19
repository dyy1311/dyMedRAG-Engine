"""路由 CLI。--intent 必填；默认不调 N4（--no-retrieve）也可只看名单。"""
from __future__ import annotations

import argparse
import json
import sqlite3
import sys
from pathlib import Path
from typing import Any, Callable

import yaml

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
from tools.retrieval.scope import list_fts5_tables  # noqa: E402
from tools.retrieval.terms import align_query, load_glossaries  # noqa: E402
from tools.route.chain import empty_chain  # noqa: E402
from tools.route.detect import detect_disease_keys_aligned, detect_hit_subjects  # noqa: E402
from tools.route.route import RouteError, RoutePlan, bundle_collections, route  # noqa: E402
from tools.vector.embed import EmbedError, embed_texts  # noqa: E402
from tools.vector.index_recipe import physical_collection, sparse_db_rel  # noqa: E402
from tools.vector.store import QdrantHttp, StoreError  # noqa: E402
from tools.wiki.hang import attach_hangs, wiki_hang_config  # noqa: E402
from tools.wiki.store import WikiError  # noqa: E402


def _corpus_cfg(repo: Path) -> dict[str, Any]:
    data = yaml.safe_load((repo / "corpus_config.yaml").read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise RouteError("corpus_config.yaml 不是映射")
    return data


def existing_tables(repo: Path, rag: dict[str, Any]) -> set[str]:
    db_path = repo / sparse_db_rel(cfg_index_id(rag))
    if not db_path.is_file():
        raise RouteError(f"缺少 sparse.sqlite: {db_path}")
    conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
    try:
        return set(list_fts5_tables(conn))
    finally:
        conn.close()


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(description="0014 意图路由。--intent 必填，不默认 medical。")
    p.add_argument("--query", required=True, help="用户提问")
    p.add_argument("--intent", required=True, choices=("medical", "non_medical"))
    p.add_argument("--disease", action="append", default=None, help="注入疾病谱 key，可重复")
    p.add_argument("--hit-subject", action="append", default=None, dest="hit_subject")
    p.add_argument("--drug", action="append", default=None)
    p.add_argument("--include", action="append", default=None)
    p.add_argument("--exclude", action="append", default=None)
    p.add_argument("--only", action="append", default=None)
    p.add_argument("--no-retrieve", action="store_true", dest="no_retrieve")
    p.add_argument("--repo", type=Path, default=None, help=argparse.SUPPRESS)
    return p


def run_once(
    *,
    query: str,
    intent: str,
    disease_keys: list[str] | None = None,
    hit_subjects: list[str] | None = None,
    drug_keys: list[str] | None = None,
    include: list[str] | None = None,
    exclude: list[str] | None = None,
    only: list[str] | None = None,
    retrieve_fn: Callable[..., dict] | None = None,
    no_retrieve: bool = False,
    repo: Path | None = None,
) -> dict[str, Any]:
    """组名单；retrieve_fn 若给出且名单非空则恰好调用一次。"""
    repo = repo or ROOT
    rag = load_rag(repo)
    corpus = _corpus_cfg(repo)
    cfg = bundle_collections(rag, corpus)
    existing = existing_tables(repo, rag)
    aliases = rag.get("route_hit_aliases") or {}
    disease_aliases = rag["route_disease_aliases"]
    if disease_keys is None:
        gloss = load_glossaries(terms_paths(repo, rag))
        disease_keys = detect_disease_keys_aligned(query, disease_aliases, gloss)
    if hit_subjects is None:
        hit_subjects = detect_hit_subjects(query, aliases)
    if drug_keys is None:
        drug_keys = []
    plan = route(
        intent,
        disease_keys=list(disease_keys),
        hit_subjects=list(hit_subjects),
        drug_keys=list(drug_keys),
        collections_cfg=cfg,
        existing_tables=existing,
        include=include or (),
        exclude=exclude or (),
        only=only,
    )
    chain = empty_chain() if plan.build_chain else None
    hits = None
    if retrieve_fn is not None and plan.collections:
        hits = retrieve_fn(query, plan.collections)
    return {"plan": plan, "chain": chain, "hits": hits}


def _print_plan(plan: RoutePlan, chain: dict | None) -> None:
    print(
        "[route] "
        f"collections={','.join(plan.collections) or '-'} "
        f"fetch_safety={str(plan.fetch_safety).lower()} "
        f"build_chain={str(plan.build_chain).lower()}"
    )
    if chain is not None:
        print(f"[chain] gaps={','.join(chain['gaps'])}")
        print(json.dumps(chain, ensure_ascii=False))


def _n4_retrieve(query: str, collections: list[str], *, repo: Path, rag: dict) -> dict:
    """只调用冻结 retrieve；连接装配在本消费者，不复制 RRF。"""
    sw = load_stopwords(stopword_path(repo, rag))
    tables = load_glossaries(terms_paths(repo, rag))
    candidate_k, topk, sparse_k, min_should_match = retrieval_params(rag)
    rrf_k = fusion_k(rag)
    iid = cfg_index_id(rag)
    policy = license_policy(rag)
    db_path = repo / sparse_db_rel(iid)
    conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
    try:
        client = QdrantHttp(repo=repo)
        client.health()

        def dense_search(registry, vector, limit, payload_filter):
            phys = physical_collection(iid, registry)
            points = client.search(
                phys, vector, limit=limit, payload_filter=payload_filter
            )
            rows = []
            for point in points:
                payload = point.get("payload") or {}
                tid = payload.get("text_id")
                if not tid:
                    raise RetrievalError(f"{phys} 命中缺 text_id")
                rows.append({
                    "text_id": tid,
                    "vector_id": str(point.get("id") or payload.get("vector_id") or ""),
                    "corpus_id": payload.get("corpus_id"),
                    "collection": payload.get("collection"),
                    "layer": payload.get("layer"),
                    "source_type": payload.get("source_type"),
                    "reference_role": payload.get("reference_role"),
                    "license": payload.get("license"),
                    "license_status": payload.get("license_status"),
                    "year": payload.get("year"),
                })
            return rows

        aligned = align_query(query, tables)
        qvec = embed_texts([aligned], repo=repo)[0]
        groups = retrieve(
            aligned,
            collections,
            sparse_conn=conn,
            dense_search=dense_search,
            query_vector=qvec,
            stopwords=sw,
            candidate_k=candidate_k,
            topk=topk,
            rrf_k=rrf_k,
            commercial=False,
            license_policy=policy,
            sparse_k=sparse_k,
            min_should_match=min_should_match,
        )
        joined = {}
        for name, rows in groups.items():
            joined[name] = join_hits(rows, repo=repo) if rows else []
        joined = rerank_joined(joined, query, repo=repo)
        hang_mode, hang_divisor = wiki_hang_config(repo)
        if hang_mode == "mandatory":
            joined = attach_hangs(
                joined,
                hang_mode=hang_mode,
                hang_divisor=hang_divisor,
                repo=repo,
            )
        return joined
    finally:
        conn.close()


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    repo = args.repo or ROOT
    try:
        retrieve_fn = None
        if not args.no_retrieve:
            rag = load_rag(repo)

            def retrieve_fn(query, collections, **_k):
                return _n4_retrieve(query, collections, repo=repo, rag=rag)

        out = run_once(
            query=args.query,
            intent=args.intent,
            disease_keys=args.disease,
            hit_subjects=args.hit_subject,
            drug_keys=args.drug,
            include=args.include,
            exclude=args.exclude,
            only=args.only,
            retrieve_fn=retrieve_fn,
            no_retrieve=args.no_retrieve,
            repo=repo,
        )
        _print_plan(out["plan"], out["chain"])
        if out["hits"] is not None:
            for name in out["plan"].collections:
                n = len(out["hits"].get(name) or [])
                print(f"  {name} hits={n}")
    except RouteError as exc:
        print(f"[usage] {exc}", file=sys.stderr)
        return 2
    except (QueryError, RetrievalConfigError, RetrievalError, JoinError, RerankError,
            StoreError, EmbedError, WikiError, OSError, KeyError, ValueError) as exc:
        print(f"probe 失败: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
