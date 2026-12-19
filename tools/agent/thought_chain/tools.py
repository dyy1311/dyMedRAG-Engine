"""按 agent_config.fill_chain_tools 调度。模型每轮一件。"""
from __future__ import annotations

import json
import sqlite3
from datetime import date
from pathlib import Path
from typing import Any

from tools.retrieval.timing import measure
from tools.agent.thought_chain.config import ThoughtChainError, load_agent, load_n4_collections
from tools.agent.thought_chain.i18n import clip_tool
from tools.retrieval.config import (
    fusion_k,
    index_id as cfg_index_id,
    license_policy,
    load_rag,
    rerank_params,
    rerank_workers,
    retrieval_params,
    safety_section_types,
    stopword_path,
    terms_paths,
)
from tools.retrieval.join import JoinError, fetch_texts, join_hits
from tools.retrieval.rerank import apply_rerank
from tools.retrieval.l2 import (
    DrugCatalog,
    L2Error,
    SIDECAR_REL,
    fetch_safety,
    is_set_id,
    lookup_drug,
    resolve_drug,
)
from tools.retrieval.query import load_stopwords
from tools.retrieval.retrieve import RetrievalError, retrieve, retrieve_dense, retrieve_sparse
from tools.retrieval.scope import list_fts5_tables
from tools.retrieval.terms import align_query, load_glossaries
from tools.vector.embed import embed_texts
from tools.vector.index_recipe import physical_collection, sparse_db_rel
from tools.vector.store import QdrantHttp
from tools.wiki.assemble import assemble
from tools.wiki.catalog import catalog
from tools.wiki.disclose import disclose
from tools.wiki.hang import hang
from tools.runtime.rerank import RerankError
from tools.wiki.store import WikiError

ROOT = Path(__file__).resolve().parents[3]


def _forbid_layer(name: str) -> None:
    parts = set(str(name).split("_"))
    if "l2" in parts or "l3" in parts:
        raise ThoughtChainError(f"禁止点名 {name}")


def resolve_retrieve_collections(
    requested: list[str] | None,
    *,
    known: set[str],
    default: list[str],
) -> list[str]:
    """模型乱填 core/wiki 时直接拒绝，缺省用 RoutePlan。"""
    if not requested:
        chosen = list(default)
        if not chosen:
            raise ThoughtChainError("retrieve 无 collections")
        return chosen
    bad = [n for n in requested if n not in known]
    if bad:
        sample = ", ".join(sorted(known)[:8])
        raise ThoughtChainError(
            f"未知 collection {bad}。collections 缺省不填；"
            f"若填必须是 sparse 表名，例如 {sample}"
        )
    for name in requested:
        _forbid_layer(name)
    return list(requested)


def clip_hit_text(text: str, hit_chars: int) -> str:
    """单条命中正文截到 loop.observation_hit_chars。"""
    raw = str(text or "")
    if len(raw) <= hit_chars:
        return raw
    return raw[:hit_chars] + "..."


def _truncate(obj: Any, limit: int, lang: str) -> str:
    text = obj if isinstance(obj, str) else json.dumps(obj, ensure_ascii=False)
    return clip_tool(text, limit, lang)


class RetrievalSession:
    """开场混合检索与后续三路检索共用连接。"""

    def __init__(
        self,
        repo: Path,
        *,
        observation_hits: int,
        observation_hit_chars: int,
    ):
        self.repo = repo
        self.observation_hits = observation_hits
        self.observation_hit_chars = observation_hit_chars
        self.rag = load_rag(repo)
        self.stopwords = load_stopwords(stopword_path(repo, self.rag))
        self.glossaries = load_glossaries(terms_paths(repo, self.rag))
        self.candidate_k, self.topk, self.sparse_k, self.min_should_match = retrieval_params(self.rag)
        self.rerank_enabled, self.rerank_keep, self.rerank_doc_chars, self.rerank_instruct = (
            rerank_params(self.rag)
        )
        self.rrf_k = fusion_k(self.rag)
        self.iid = cfg_index_id(self.rag)
        self.policy = license_policy(self.rag)
        self.db_path = repo / sparse_db_rel(self.iid)
        self.conn = sqlite3.connect(f"file:{self.db_path}?mode=ro", uri=True)
        self.client = QdrantHttp(repo=repo)
        self.client.health()
        self.default_collections: list[str] = []
        self.known_tables = set(list_fts5_tables(self.conn))
        self.collection_enum = [n for n in load_n4_collections(repo=repo) if n in self.known_tables]
        self._drugs = DrugCatalog(repo, enabled=self.rag["collections"]["l2"]["status"] != "reserved")

    def drugs(self) -> DrugCatalog:
        return self._drugs

    def close(self) -> None:
        self.conn.close()
        self.client.session.close()

    def dense_search(self, registry, vector, limit, payload_filter):
        phys = physical_collection(self.iid, registry)
        points = self.client.search(phys, vector, limit=limit, payload_filter=payload_filter)
        rows = []
        for point in points:
            payload = point.get("payload") or {}
            tid = payload.get("text_id")
            if not tid:
                raise ThoughtChainError(f"{phys} 命中缺 text_id")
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

    def _collections(self, names: list[str] | None) -> list[str]:
        return resolve_retrieve_collections(
            names,
            known=self.known_tables,
            default=self.default_collections,
        )

    def _join(self, groups: dict[str, list[dict]], query: str) -> dict[str, list[dict]]:
        joined: dict[str, list[dict]] = {}
        for name, rows in groups.items():
            if not rows:
                joined[name] = []
                continue
            joined[name] = join_hits(rows, repo=self.repo)
        from tools.agent.session import retrieval_history

        retrieval_history.before_rerank(joined, query)
        ranked = apply_rerank(
            joined,
            query,
            enabled=self.rerank_enabled,
            workers=rerank_workers(self.rag),
            keep=self.rerank_keep,
            max_doc_chars=self.rerank_doc_chars,
            instruct=self.rerank_instruct,
        )
        out = {}
        for name, rows in ranked.items():
            slim = []
            for hit in rows[: self.observation_hits]:
                item = dict(hit)
                item["text"] = clip_hit_text(
                    str(item.get("text") or ""), self.observation_hit_chars
                )
                slim.append(item)
            out[name] = slim
        return out

    def hybrid(self, query: str, collections: list[str] | None = None) -> dict[str, list[dict]]:
        from tools.agent.session import retrieval_history

        names = self._collections(collections)
        aligned = align_query(query, self.glossaries)
        retrieval_history.aligned_query(aligned, names)
        with measure("embedding"):
            qvec = embed_texts([aligned], repo=self.repo)[0]
        groups = retrieve(
            aligned,
            names,
            sparse_conn=self.conn,
            dense_search=self.dense_search,
            query_vector=qvec,
            stopwords=self.stopwords,
            candidate_k=self.candidate_k,
            topk=self.topk,
            rrf_k=self.rrf_k,
            commercial=False,
            license_policy=self.policy,
            sparse_k=self.sparse_k,
            min_should_match=self.min_should_match,
        )
        return self._join(groups, query)

    def sparse(self, query: str, collections: list[str] | None = None) -> dict[str, list[dict]]:
        from tools.agent.session import retrieval_history

        names = self._collections(collections)
        aligned = align_query(query, self.glossaries)
        retrieval_history.aligned_query(aligned, names)
        groups = retrieve_sparse(
            aligned,
            names,
            sparse_conn=self.conn,
            stopwords=self.stopwords,
            candidate_k=self.candidate_k,
            topk=self.topk,
            commercial=False,
            license_policy=self.policy,
            sparse_k=self.sparse_k,
            min_should_match=self.min_should_match,
        )
        return self._join(groups, query)

    def dense(self, query: str, collections: list[str] | None = None) -> dict[str, list[dict]]:
        from tools.agent.session import retrieval_history

        names = self._collections(collections)
        aligned = align_query(query, self.glossaries)
        retrieval_history.aligned_query(aligned, names)
        with measure("embedding"):
            qvec = embed_texts([aligned], repo=self.repo)[0]
        groups = retrieve_dense(
            names,
            dense_search=self.dense_search,
            query_vector=qvec,
            candidate_k=self.candidate_k,
            topk=self.topk,
            commercial=False,
            license_policy=self.policy,
        )
        return self._join(groups, query)


def _resolve_enum(
    arg: dict[str, Any],
    overlays: dict[str, list[Any]] | None,
) -> list[Any] | None:
    src = arg.get("enum_from")
    if src:
        if not overlays or src not in overlays:
            raise ThoughtChainError(f"未知 enum_from {src}")
        return list(overlays[src])
    enum = arg.get("enum")
    return list(enum) if enum is not None else None


def _check_args(
    name: str,
    spec: dict[str, Any],
    args: dict[str, Any],
    *,
    enums: dict[str, list[Any]] | None = None,
) -> dict[str, Any]:
    allowed = spec.get("args") or {}
    extra = set(args) - set(allowed)
    if extra:
        raise ThoughtChainError(f"{name} 未知参数 {sorted(extra)}")
    out = {}
    for arg_name, arg in allowed.items():
        if arg.get("required") and arg_name not in args:
            raise ThoughtChainError(f"{name} 缺参数 {arg_name}")
        if arg_name not in args:
            continue
        val = args[arg_name]
        enum = _resolve_enum(arg, enums)
        if enum is not None:
            if isinstance(val, list):
                bad = [x for x in val if x not in enum]
                if bad:
                    raise ThoughtChainError(f"{name}.{arg_name} 含非法值 {bad}，须 ∈ {enum}")
            elif val not in enum:
                raise ThoughtChainError(f"{name}.{arg_name} 不在 {enum}")
        out[arg_name] = val
    return out


def _enum_overlays(spec: dict[str, Any], session: RetrievalSession) -> dict[str, list[Any]]:
    need = any(
        (arg or {}).get("enum_from") == "n4_collections"
        for arg in (spec.get("args") or {}).values()
    )
    if not need:
        return {}
    names = getattr(session, "collection_enum", None)
    if names is None:
        names = load_n4_collections()
    return {"n4_collections": list(names)}


_SAFETY_CORE = (
    "contraindications",
    "boxed_warning",
    "warnings_and_cautions",
    "adverse_reactions",
    "drug_interactions",
    "use_in_specific_populations",
)


def _core_missing(result: dict[str, Any]) -> int:
    missing = 0
    for key in _SAFETY_CORE:
        rec = result.get(key)
        text = ""
        status = ""
        if isinstance(rec, dict):
            text = str(rec.get("text") or "").strip()
            status = str(rec.get("status") or "")
        if status == "missing" or not text:
            missing += 1
    return missing


def _name_matches(drug_name: str, needle: str) -> bool:
    """药名与 aligned 逐字相等，或以 aligned 加一个空格开头（盐、酯、剂型）。"""
    name = str(drug_name or "").casefold()
    if not needle or not name:
        return False
    return name == needle or name.startswith(needle + " ")


def _brand_names(rows: list[dict[str, Any]]) -> str:
    seen: list[str] = []
    for row in rows:
        label = str(row.get("drug_name") or "").strip()
        if label and label not in seen:
            seen.append(label)
    return "、".join(seen)


def fetch_label_resolved(
    name: str,
    *,
    session: RetrievalSession,
    repo: Path,
) -> dict[str, Any]:
    """药名或盐名对得上时，宿主按版本从新到旧取安全段较全的一条。商品名不默抽。"""
    result = execute_tool("fetch_safety", {"set_id": name}, session=session, repo=repo)
    if not isinstance(result, dict):
        return {"error": "说明书结果不是对象"}
    candidates = result.get("candidates")
    if not isinstance(candidates, list) or not candidates:
        return result
    needle = str(result.get("aligned") or result.get("query") or name).casefold()
    picked = [row for row in candidates if _name_matches(str(row.get("drug_name") or ""), needle)]
    brands = [row for row in candidates if row not in picked]
    picked.sort(key=lambda row: str(row.get("version_date") or ""), reverse=True)
    if not picked:
        return result
    brands_text = _brand_names(brands)
    last = result
    for row in picked[:2]:
        sid = str(row.get("set_id") or "").strip()
        if not sid:
            continue
        got = execute_tool("fetch_safety", {"set_id": sid}, session=session, repo=repo)
        if not isinstance(got, dict) or got.get("error"):
            last = got if isinstance(got, dict) else last
            continue
        last = got
        if _core_missing(got) < 4:
            note = f"宿主取与药名一致或盐名一致、版本最新的一条 {sid}"
            if brands_text:
                note += "。商品名：" + brands_text
            got["host_pick"] = note
            return got
    if isinstance(last, dict):
        last["host_pick"] = "同名或盐名条目的安全段不完整，没有更完整的下一条"
    return last


def execute_tool(
    name: str,
    args: dict[str, Any],
    *,
    session: RetrievalSession,
    repo: Path,
) -> Any:
    """跑填链工具，返回结构化对象。截断留给 dispatch / 本轮事件。"""
    agent = load_agent(repo=repo)
    tools = agent["fill_chain_tools"]
    if name not in tools:
        raise ThoughtChainError(f"未注册工具 {name}")
    spec = tools[name]
    try:
        checked = _check_args(name, spec, args, enums=_enum_overlays(spec, session))
        return _run(name, checked, session=session, repo=repo)
    except L2Error as exc:
        return {"error": str(exc).split("\n", 1)[0], **exc.payload}
    except (
        ThoughtChainError,
        WikiError,
        JoinError,
        RetrievalError,
        RerankError,
        sqlite3.Error,
    ) as exc:
        return {"error": str(exc)}


def dispatch(
    name: str,
    args: dict[str, Any],
    *,
    session: RetrievalSession,
    limit: int,
    repo: Path,
    lang: str = "zh",
) -> str:
    return _truncate(
        execute_tool(name, args, session=session, repo=repo),
        limit,
        lang,
    )


def _label_year(row: dict | None) -> int | None:
    """只采用同一条目录记录中可相互核对的年份和版本日期。"""
    if not row or row.get("year_status") != "known" or type(row.get("year")) is not int:
        return None
    version = str(row.get("version_date") or "")
    try:
        parsed = date.fromisoformat(version)
    except ValueError:
        return None
    if parsed.isoformat() == version and parsed.year == row["year"]:
        return parsed.year
    return None


def _run(name: str, args: dict[str, Any], *, session: RetrievalSession, repo: Path) -> Any:
    # catalog / disclose 两件：L0 每条带 unit_id；下钻子节点带 unit_id+摘要。不要再拆第三个工具。
    if name == "wiki_catalog":
        return catalog(repo, corpus_id=args.get("corpus_id"))
    if name == "wiki_disclose":
        uid = args.get("unit_id")
        if uid:
            return disclose(repo, unit_id=str(uid))
        level = args.get("level")
        corpus = args.get("corpus_id")
        return disclose(
            repo,
            level=int(level) if level is not None else None,
            corpus_id=str(corpus) if corpus else None,
        )
    if name == "wiki_assemble":
        return assemble(
            repo,
            unit_id=str(args["unit_id"]),
            assemble_text=bool(args.get("assemble_text") or False),
        )
    if name == "wiki_hang":
        return hang(repo, list(args["text_ids"]))
    if name == "retrieve":
        return session.hybrid(str(args["query"]), args.get("collections"))
    if name == "retrieve_sparse":
        return session.sparse(str(args["query"]), args.get("collections"))
    if name == "retrieve_dense":
        return session.dense(str(args["query"]), args.get("collections"))
    if name == "fetch_safety":
        rag = session.rag
        if rag.get("collections", {}).get("l2", {}).get("status") == "reserved":
            raise L2Error("未启用说明书层，未检索到安全段")
        types = safety_section_types(rag)
        sidecar = repo / SIDECAR_REL
        raw = str(args["set_id"]).strip()
        row = None
        # 中文化学名称也可能恰好有四个连字符。
        if raw.isascii() and is_set_id(raw):
            set_id = raw
            row = lookup_drug(set_id, session.drugs())
        else:
            row = resolve_drug(raw, session.drugs(), tables=session.glossaries)
            set_id = str(row["set_id"])
        sections = fetch_safety(set_id, sidecar, types)
        year = _label_year(row)
        return {
            "kind": "drug",
            "set_id": set_id,
            "drug_name": str((row or {}).get("drug_name") or ""),
            **({"year": year} if year is not None else {}),
            **sections,
        }
    if name == "lookup_text":
        return fetch_texts(
            list(args["text_ids"]),
            repo=repo,
            conn=session.conn,
            tables=sorted(session.known_tables),
        )
    raise ThoughtChainError(f"未实现 {name}")
