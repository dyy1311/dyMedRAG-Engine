"""embed / Qdrant 只读巡检（对齐 corpus_patrol 的 quick/full 与 I-21）。

quick：存在、条数、账本对齐、ID 集合（切片变了 text_id 会变）。
full：再现场重算 vector_id / content_hash / text_id，核 L2；Qdrant 再对 payload 与向量。
不调嵌入 API，不写盘。账本只当快照，不当重算输入。
"""
from __future__ import annotations

import argparse
import json
import math
import sqlite3
import sys
from dataclasses import dataclass
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from tools.vector.embed import make_vector_id  # noqa: E402
from tools.vector.index_recipe import (  # noqa: E402
    IndexRecipeError,
    physical_collection,
    recipe_path,
    require_fts5,
    resolve as resolve_recipe,
    sparse_manifest_path,
    sparse_table,
)
from tools.vector.sparse_tokenize import tokenize  # noqa: E402
from tools.vector.scope import (  # noqa: E402
    ScopeError,
    default_embed_manifest,
    default_index_manifest,
    default_vector_manifest,
    file_sha256,
    read_jsonl,
    resolve_embed,
    resolve_index,
)
from tools.vector.store import QdrantHttp, StoreError  # noqa: E402
from tools.vector.structure import (  # noqa: E402
    content_hash,
    retrieval_text,
    text_id as make_text_id,
)

# L2 / 向量比对容差：Qdrant 存 f32，不能按比特相等
_VEC_TOL = 1e-3
_L2_TOL = 1e-3
_EXAMPLES = 5


@dataclass(frozen=True)
class Issue:
    code: str
    corpus_id: str
    detail: str


def _examples(items: list[str], n: int = _EXAMPLES) -> str:
    if not items:
        return ""
    head = items[:n]
    extra = f" …共{len(items)}" if len(items) > n else ""
    return "[" + ", ".join(head) + "]" + extra


def _print_issues(title: str, issues: list[Issue], *, mode: str, docs: int) -> int:
    for item in issues:
        print(f"  {item.code:<18} {item.corpus_id}  {item.detail}")
    print(f"[{title}] mode={mode} docs={docs} issues={len(issues)}")
    return 1 if issues else 0


def _add_scope(parser: argparse.ArgumentParser) -> None:
    scope = parser.add_mutually_exclusive_group(required=True)
    scope.add_argument("--all", action="store_true", help="范围内全部篇")
    scope.add_argument("--group", metavar="GROUP", help="按 ingest 组")
    scope.add_argument("--corpus", metavar="ID", help="单篇 corpus_id")
    parser.add_argument(
        "--mode",
        choices=("quick", "full"),
        default="quick",
        help="quick=条数+ID；full=再重算哈希/向量（默认 quick）",
    )
    parser.add_argument("--repo", type=Path, default=None, help=argparse.SUPPRESS)


def _by_id(rows: list[dict]) -> dict[str, dict]:
    out: dict[str, dict] = {}
    for row in rows:
        cid = str(row.get("corpus_id") or "")
        if cid:
            out[cid] = row
    return out


def _corpus_filter(corpus_id: str) -> dict:
    return {"must": [{"key": "corpus_id", "match": {"value": corpus_id}}]}


def _as_vector(raw) -> list[float] | None:
    if raw is None:
        return None
    if isinstance(raw, list):
        return [float(x) for x in raw]
    if isinstance(raw, dict) and len(raw) == 1:
        val = next(iter(raw.values()))
        if isinstance(val, list):
            return [float(x) for x in val]
    return None


def _l2(vec: list[float]) -> float:
    return math.sqrt(sum(x * x for x in vec))


def _vec_changed(left: list[float], right: list[float]) -> bool:
    if len(left) != len(right):
        return True
    return any(not math.isfinite(a - b) or abs(a - b) > _VEC_TOL for a, b in zip(left, right))


def _load_text_chunks(path: Path) -> list[dict]:
    rows = []
    with path.open(encoding="utf-8") as fh:
        for line in fh:
            if not line.strip():
                continue
            row = json.loads(line)
            if row.get("record_type") == "text_chunk":
                rows.append(row)
    return rows


def run_embed(*, repo: Path, all_docs: bool, group: str | None, corpus: str | None, mode: str) -> list[Issue]:
    recipe = resolve_recipe(repo=repo)
    model = str(recipe.dense["model"])
    dim = int(recipe.dense["dim"])
    vector_root = repo / "vector"
    slice_rows = _by_id(read_jsonl(default_vector_manifest(repo)))
    embed_rows = _by_id(read_jsonl(default_embed_manifest(repo)))
    scope = resolve_embed(
        all_docs=all_docs, group=group, corpus=corpus, repo=repo
    )
    issues: list[Issue] = []
    expected_files: set[str] = set()

    for doc in scope.to_process:
        cid = doc.corpus_id
        sliced = slice_rows.get(cid)
        if sliced is None:
            issues.append(Issue("missing_slice", cid, "不在 vector/manifest.jsonl"))
            continue
        n_chunks = int(sliced.get("n_chunks") or 0)
        text_path = vector_root / doc.text_rel
        rec = embed_rows.get(cid)
        if rec is None:
            issues.append(Issue("missing_manifest", cid, "已切片但未入 embed_manifest"))
            continue
        rel = str(rec.get("embed_path") or "")
        expected_files.add(rel)
        embed_path = vector_root / rel
        if not embed_path.is_file():
            issues.append(Issue("missing_file", cid, f"{rel} 不存在"))
            continue
        if not text_path.is_file():
            issues.append(Issue("missing_text", cid, f"{doc.text_rel} 不存在"))
            continue

        n_file = 0
        seen_text: set[str] = set()
        seen_vec: set[str] = set()
        n_model = n_dim = n_vid = n_l2 = 0
        dup_text: list[str] = []
        dup_vec: list[str] = []
        with embed_path.open(encoding="utf-8") as fh:
            for line in fh:
                if not line.strip():
                    continue
                n_file += 1
                row = json.loads(line)
                if not isinstance(row, dict):
                    raise ValueError(f"{cid} 第 {n_file} 条嵌入记录须为对象")
                tid = str(row.get("text_id") or "")
                vid = str(row.get("vector_id") or "")
                got_model = str(row.get("embedding_model") or "")
                got_dim = row.get("dim")
                vec = row.get("embedding")
                n_vec = len(vec) if isinstance(vec, list) else -1
                if got_model != model:
                    n_model += 1
                if got_dim != dim or n_vec != dim:
                    n_dim += 1
                if tid in seen_text:
                    dup_text.append(tid)
                if vid in seen_vec:
                    dup_vec.append(vid)
                seen_text.add(tid)
                seen_vec.add(vid)
                if vid != make_vector_id(tid, model):
                    n_vid += 1
                if mode == "full" and isinstance(vec, list) and n_vec == dim:
                    n2 = _l2([float(x) for x in vec])
                    if not math.isfinite(n2) or abs(n2 - 1.0) > _L2_TOL:
                        n_l2 += 1
        if n_model:
            issues.append(Issue("model", cid, f"{n_model} 行 embedding_model ≠ {model}"))
        if n_dim:
            issues.append(Issue("dim", cid, f"{n_dim} 行 dim/len ≠ {dim}"))
        if n_vid:
            issues.append(Issue("vector_id", cid, f"{n_vid} 行 vector_id 与 text_id+model 复算不一致"))
        if n_l2:
            issues.append(Issue("l2", cid, f"{n_l2} 行 L2 与 1 的差 > {_L2_TOL}"))
        if dup_text or dup_vec:
            issues.append(
                Issue(
                    "dup_id",
                    cid,
                    f"重复 text_id={len(dup_text)}{_examples(dup_text)} "
                    f"vector_id={len(dup_vec)}{_examples(dup_vec)}",
                )
            )

        n_ledger = int(rec.get("n_vectors") or 0)
        if n_file != n_ledger or n_file != n_chunks:
            issues.append(
                Issue(
                    "count",
                    cid,
                    f"file={n_file} n_vectors={n_ledger} n_chunks={n_chunks}",
                )
            )
        if str(rec.get("embedding_model") or "") != model or int(rec.get("dim") or 0) != dim:
            issues.append(
                Issue(
                    "model",
                    cid,
                    f"账本 model/dim={rec.get('embedding_model')}/{rec.get('dim')} ≠ {model}/{dim}",
                )
            )

        chunks = _load_text_chunks(text_path)
        slice_ids = {str(c.get("text_id") or "") for c in chunks}
        missing = sorted(slice_ids - seen_text)
        extra = sorted(seen_text - slice_ids)
        if missing or extra:
            issues.append(
                Issue(
                    "id_set",
                    cid,
                    f"切片有embed无={len(missing)}{_examples(missing)} "
                    f"embed有切片无={len(extra)}{_examples(extra)}",
                )
            )
        if mode == "full":
            n_hash = n_tid = 0
            for chunk in chunks:
                body = str(chunk.get("text") or "")
                digest = content_hash(body)
                if digest != str(chunk.get("content_hash") or ""):
                    n_hash += 1
                want = make_text_id(
                    cid,
                    str(chunk.get("unit_id") or ""),
                    int(chunk.get("chunk_index") or 0),
                    digest,
                )
                if want != str(chunk.get("text_id") or ""):
                    n_tid += 1
            if n_hash:
                issues.append(Issue("text_hash", cid, f"{n_hash} 块 content_hash 与正文重算不一致"))
            if n_tid:
                issues.append(Issue("text_id", cid, f"{n_tid} 块 text_id 与 corpus/unit/index/hash 复算不一致"))

    if all_docs or group:
        embed_root = vector_root / "embed"
        scan_root = (embed_root / group) if group else embed_root
        if scan_root.is_dir():
            for path in scan_root.rglob("*.jsonl"):
                rel = path.relative_to(vector_root).as_posix()
                if rel not in expected_files:
                    issues.append(Issue("orphan_file", rel, "磁盘有文件但 embed_manifest 无行"))

    return issues


def _qdrant_vector_map(path: Path) -> dict[str, tuple[str, list[float]]]:
    """vector_id → (text_id, embedding)。按篇加载。"""
    out: dict[str, tuple[str, list[float]]] = {}
    with path.open(encoding="utf-8") as fh:
        for line in fh:
            if not line.strip():
                continue
            row = json.loads(line)
            vid = str(row.get("vector_id") or "")
            tid = str(row.get("text_id") or "")
            vec = row.get("embedding")
            if vid and isinstance(vec, list):
                out[vid] = (tid, [float(x) for x in vec])
    return out


def run_qdrant(*, repo: Path, all_docs: bool, group: str | None, corpus: str | None, mode: str) -> list[Issue]:
    recipe = resolve_recipe(repo=repo)
    sealed = recipe_path(recipe.index_id, repo=repo)
    issues: list[Issue] = []
    if not sealed.is_file():
        issues.append(Issue("recipe_unsealed", recipe.index_id, f"{sealed} 不存在"))
        return issues
    old = json.loads(sealed.read_text(encoding="utf-8")).get("fingerprint")
    if old != recipe.fingerprint:
        issues.append(
            Issue(
                "recipe",
                recipe.index_id,
                f"已封印 {old} ≠ 现配置 {recipe.fingerprint}",
            )
        )
        return issues

    try:
        client = QdrantHttp(repo=repo)
        client.health()
    except StoreError as exc:
        issues.append(Issue("not_ready", recipe.index_id, str(exc)))
        return issues

    embed_rows = _by_id(read_jsonl(default_embed_manifest(repo)))
    q_rows = _by_id(read_jsonl(default_index_manifest(repo, recipe.index_id)))
    scope = resolve_index(
        all_docs=all_docs,
        group=group,
        corpus=corpus,
        index_id=recipe.index_id,
        repo=repo,
    )
    vector_root = repo / "vector"
    live_names = set(client.list_collection_names())
    expected_coll: dict[str, list[str]] = {}
    prefix = f"{recipe.index_id}__"

    for doc in scope.to_process:
        cid = doc.corpus_id
        rec = q_rows.get(cid)
        if rec is None:
            issues.append(Issue("missing_load", cid, "已嵌入但未入 qdrant_manifest"))
            continue
        qname = str(rec.get("qdrant_collection") or "")
        want_name = physical_collection(recipe.index_id, str(rec.get("collection") or ""))
        if qname != want_name:
            issues.append(Issue("collection", cid, f"账本 {qname} ≠ {want_name}"))
        expected_coll.setdefault(qname, []).append(cid)
        if qname not in live_names:
            issues.append(Issue("missing_collection", cid, qname))
            continue
        info = client.collection_info(qname) or {}
        cfg = ((info.get("config") or {}).get("params") or {}).get("vectors") or {}
        size = cfg.get("size")
        distance = str(cfg.get("distance") or "").lower()
        if size != recipe.dense["dim"] or distance != "cosine":
            issues.append(
                Issue(
                    "dim",
                    qname,
                    f"size/distance={size}/{cfg.get('distance')} ≠ {recipe.dense['dim']}/Cosine",
                )
            )
        n_live = client.count(qname, _corpus_filter(cid))
        n_ledger = int(rec.get("n_points") or 0)
        n_embed = int(embed_rows.get(cid, {}).get("n_vectors") or doc.n_vectors)
        if n_live != n_ledger or n_live != n_embed:
            issues.append(
                Issue(
                    "corpus_count",
                    cid,
                    f"qdrant={n_live} n_points={n_ledger} n_vectors={n_embed}",
                )
            )
        if str(rec.get("index_id") or "") != recipe.index_id:
            issues.append(Issue("recipe", cid, f"账本 index_id={rec.get('index_id')}"))
        if str(rec.get("embedding_model") or "") != recipe.dense["model"]:
            issues.append(
                Issue("model", cid, f"账本 model={rec.get('embedding_model')}")
            )

        if mode != "full":
            continue
        embed_rel = str(embed_rows.get(cid, {}).get("embed_path") or doc.embed_rel)
        embed_path = vector_root / embed_rel
        if not embed_path.is_file():
            issues.append(Issue("missing_file", cid, f"{embed_rel} 不存在，无法对向量"))
            continue
        source = _qdrant_vector_map(embed_path)
        live_ids: list[str] = []
        n_payload = 0
        n_vec = 0
        for point in client.scroll(
            qname,
            payload_filter=_corpus_filter(cid),
            with_payload=True,
            with_vector=True,
        ):
            pid = str(point.get("id") or "")
            live_ids.append(pid)
            payload = point.get("payload") or {}
            if (
                str(payload.get("corpus_id") or "") != cid
                or str(payload.get("index_id") or "") != recipe.index_id
                or str(payload.get("embedding_model") or "") != recipe.dense["model"]
            ):
                n_payload += 1
            src = source.get(pid)
            if src is None:
                continue
            tid, vec = src
            if str(payload.get("text_id") or "") != tid:
                n_payload += 1
            live_vec = _as_vector(point.get("vector"))
            if live_vec is None or _vec_changed(live_vec, vec):
                n_vec += 1
        missing = [vid for vid in source if vid not in set(live_ids)]
        extra = [vid for vid in live_ids if vid not in source]
        if missing or extra:
            issues.append(
                Issue(
                    "id_set",
                    cid,
                    f"embed有库无={len(missing)}{_examples(missing)} "
                    f"库有embed无={len(extra)}{_examples(extra)}",
                )
            )
        if n_payload:
            issues.append(Issue("payload", cid, f"{n_payload} 点 payload 与 embed/recipe 不一致"))
        if n_vec:
            issues.append(Issue("vector", cid, f"{n_vec} 点向量与 embed jsonl 差 > {_VEC_TOL}"))

    # collection 级必须拿该库全账本，不能用 --corpus 子集去比整库点数
    ledger_coll: dict[str, list[str]] = {}
    for cid, rec in q_rows.items():
        ledger_coll.setdefault(str(rec.get("qdrant_collection") or ""), []).append(cid)
    for qname in expected_coll:
        if qname not in live_names:
            continue
        members = ledger_coll.get(qname, [])
        summed = sum(int((q_rows[c] or {}).get("n_points") or 0) for c in members)
        filtered = sum(client.count(qname, _corpus_filter(c)) for c in members)
        live = client.count(qname)
        if live != summed:
            issues.append(
                Issue("collection_count", qname, f"live={live} 账本合计={summed}")
            )
        if live != filtered:
            issues.append(
                Issue(
                    "extra_points",
                    qname,
                    f"live={live} 按 corpus_id 过滤合计={filtered}（有点缺 corpus_id 或不在账本）",
                )
            )

    if all_docs:
        expected_names = set(ledger_coll)
        extras = sorted(
            n for n in live_names if n.startswith(prefix) and n not in expected_names
        )
        for name in extras:
            n = client.count(name)
            issues.append(Issue("extra_collection", name, f"points={n} 不在 qdrant_manifest"))

    return issues


def main_embed(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(
        description="embed 巡检。只读；不调 API。范围：--all / --group / --corpus。"
    )
    _add_scope(p)
    args = p.parse_args(argv)
    repo = args.repo or ROOT
    try:
        issues = run_embed(
            repo=repo,
            all_docs=args.all,
            group=args.group,
            corpus=args.corpus,
            mode=args.mode,
        )
        n_docs = len(
            resolve_embed(
                all_docs=args.all, group=args.group, corpus=args.corpus, repo=repo
            ).to_process
        )
    except (ScopeError, IndexRecipeError, OSError, ValueError, json.JSONDecodeError) as exc:
        print(f"[embed-patrol] {exc}", file=sys.stderr)
        return 2
    return _print_issues("embed-patrol", issues, mode=args.mode, docs=n_docs)


def _restore_files(repo: Path, cid: str, doc: dict, emb: dict) -> list[Issue]:
    """复核交接时登记的三个文件。嵌入内容及点数由 run_embed 流式检查。"""
    root = (repo / "vector").resolve()
    issues = []
    for kind, source in (("text", doc), ("unit", doc), ("embed", emb)):
        name = f"{kind}_path"
        key = f"{kind}_sha256"
        rel = Path(str(source.get(name) or ""))
        path = root / rel
        if (rel.is_absolute() or not path.resolve().is_relative_to(root / kind)
                or not path.is_file()):
            issues.append(Issue("missing_file", cid, f"{name} 缺失或越界"))
            continue
        digest = file_sha256(path)
        if emb.get(key) != digest or (kind != "embed" and doc.get(key) != digest):
            issues.append(Issue("file_hash", cid, f"{key} 与交付文件不符"))
            continue
        if kind == "embed":
            continue
        if emb.get(name) != source.get(name):
            issues.append(Issue("path_mismatch", cid, f"两份清单的 {name} 不同"))
        rows = read_jsonl(path)
        count = "n_units" if kind == "unit" else "n_chunks"
        if not rows or len(rows) != doc.get(count) or any(
            not isinstance(r, dict) or r.get("corpus_id") != cid for r in rows
        ):
            issues.append(Issue("invalid_file", cid, f"{name} 条数或篇号不符"))
    return issues


def restore_local_issues(repo: Path, recipe, *, after_sparse: bool, allow_dense: bool = False,
                         sparse_in_progress: bool = False):
    """校验装载副本，已有稠密登记仅由稠密续跑入口逐篇核验。"""
    require_fts5()
    iid = recipe.index_id
    seal = recipe_path(iid, repo=repo)
    issues = []
    if not seal.is_file() or json.loads(seal.read_text(encoding="utf-8")) != recipe.to_json():
        issues.append(Issue("recipe", iid, "recipe.json 缺失或与目标配置不符"))
    sparse_book = sparse_manifest_path(iid, repo=repo)
    db = repo / recipe.sparse["db"]
    lookup = seal.parent / "lookup.sqlite"
    forbidden = [lookup]
    if not allow_dense:
        forbidden.append(default_index_manifest(repo, iid))
    for base in (db, lookup):
        suffixes = ("-wal", "-shm") if sparse_in_progress and base == db else ("-wal", "-shm", "-journal")
        forbidden.extend(base.with_name(base.name + suffix) for suffix in suffixes)
    if sparse_in_progress:
        if after_sparse or allow_dense:
            raise ValueError("稀疏续跑只允许稠密装载前的独立目标")
        if db.parent.resolve() != repo.resolve() / db.parent.relative_to(repo):
            issues.append(Issue("invalid_file", iid, "稀疏续跑不接受链接的索引目录"))
        for path in (db, sparse_book, db.with_name(db.name + "-journal")):
            if path == db or path.exists() or path.is_symlink():
                if path.is_symlink() or not path.is_file() or path.stat().st_nlink != 1:
                    issues.append(Issue("invalid_file", iid, f"稀疏续跑需要独立的 {path.name}"))
    elif after_sparse:
        for path in (sparse_book, db):
            if not path.is_file() or path.is_symlink():
                issues.append(Issue("missing_file", iid, f"续跑需要独立的 {path.name}"))
    else:
        forbidden.extend((sparse_book, db))
    for path in forbidden:
        if path.exists() or path.is_symlink():
            issues.append(Issue("occupied", iid, f"目标已有 {path.name}"))

    def ledger(path: Path) -> dict[str, dict]:
        rows = read_jsonl(path)
        if any(not isinstance(row, dict) for row in rows):
            raise ValueError(f"{path.name} 每行须为对象")
        by_id = _by_id(rows)
        if not rows or len(by_id) != len(rows):
            issues.append(Issue("manifest", iid, f"{path.name} 为空或 corpus_id 缺失、重复"))
        return by_id

    docs = ledger(default_vector_manifest(repo))
    embeds = ledger(default_embed_manifest(repo))
    for cid in sorted(docs.keys() ^ embeds.keys()):
        issues.append(Issue("manifest", cid, "两份清单的 corpus_id 集合不一致"))
    if not issues:
        for cid, doc in docs.items():
            issues.extend(_restore_files(repo, cid, doc, embeds[cid]))
    if not issues:
        issues.extend(run_embed(repo=repo, all_docs=True, group=None, corpus=None, mode="full"))
    if after_sparse and not issues:
        rows = ledger(sparse_book)
        if rows.keys() != docs.keys():
            issues.append(Issue("manifest", iid, "稀疏账本与切片的 corpus_id 集合不一致"))
        for cid in sorted(rows.keys() & docs.keys()):
            expected = {
                "index_id": iid, "text_sha256": docs[cid]["text_sha256"],
                "tokenizer_version": recipe.sparse["tokenizer_version"],
                "userdict_sha256": recipe.sparse["userdict_sha256"],
            }
            for key, value in expected.items():
                if rows[cid].get(key) != value:
                    issues.append(Issue("manifest", cid, f"稀疏账本 {key} 不符"))
        if not issues:
            issues.extend(run_sparse(repo=repo, all_docs=True, group=None, corpus=None, mode="full"))
    return issues, docs


def _before_restore(repo: Path, *, after_sparse: bool = False) -> int:
    """核对独立目标。只有显式续跑才允许已有完整的稀疏索引。"""
    recipe = resolve_recipe(repo=repo)
    iid = recipe.index_id
    issues, docs = restore_local_issues(repo, recipe, after_sparse=after_sparse)
    if not issues:
        client = QdrantHttp(repo=repo)
        client.health()
        if client.list_collection_names():
            issues.append(Issue("occupied", iid, "目标 Qdrant 已有集合，停止装载"))
    title = "after-sparse" if after_sparse else "before-restore"
    return _print_issues(title, issues, mode="full", docs=len(docs))


def main_qdrant(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(
        description="Qdrant 巡检。只读；不写库。范围：--all / --group / --corpus。"
    )
    _add_scope(p)
    p.add_argument("--before-restore", action="store_true",
                   help="装载前检查交付文件和空目标，须配合 --all --mode full")
    p.add_argument("--after-sparse", action="store_true",
                   help="仅完成稀疏装载时复核本地文件和空稠密目标，须配合 --all --mode full")
    args = p.parse_args(argv)
    repo = args.repo or ROOT
    try:
        if args.before_restore and args.after_sparse:
            raise ScopeError("--before-restore 与 --after-sparse 不能同时使用")
        if args.before_restore or args.after_sparse:
            if not args.all or args.mode != "full":
                raise ScopeError("装载检查需要 --all --mode full")
            return _before_restore(repo, after_sparse=args.after_sparse)
        issues = run_qdrant(
            repo=repo,
            all_docs=args.all,
            group=args.group,
            corpus=args.corpus,
            mode=args.mode,
        )
        n_docs = len(
            resolve_index(
                all_docs=args.all,
                group=args.group,
                corpus=args.corpus,
                index_id=resolve_recipe(repo=repo).index_id,
                repo=repo,
            ).to_process
        )
    except (IndexRecipeError, StoreError, OSError, ValueError, KeyError, TypeError, sqlite3.Error) as exc:
        print(f"[qdrant-patrol] {exc}", file=sys.stderr)
        return 2
    return _print_issues("qdrant-patrol", issues, mode=args.mode, docs=n_docs)


def _sparse_tables(conn: sqlite3.Connection) -> set[str]:
    """FTS5 主表（排除 shadow 表 _data/_idx/_content/_docsize/_config）。"""
    rows = conn.execute(
        "SELECT name FROM sqlite_master WHERE type='table' AND sql LIKE '%USING fts5%'"
    )
    return {r[0] for r in rows}


def sparse_corpus_issues(
    conn: sqlite3.Connection,
    *,
    corpus_id: str,
    collection: str,
    n_ledger: int,
    chunks: list[dict],
    model: str,
    mode: str,
    userdict=None,
) -> list[Issue]:
    """单篇稀疏检查：行数 / text_id 集合 / vector_id（full 再复算 content/text_id）。"""
    issues: list[Issue] = []
    table = sparse_table(collection)
    n_rows = conn.execute(
        f"SELECT count(*) FROM {table} WHERE corpus_id = ?", (corpus_id,)
    ).fetchone()[0]
    n_chunks = len(chunks)
    if n_rows != n_ledger or n_rows != n_chunks:
        issues.append(
            Issue("count", corpus_id, f"table={n_rows} n_rows={n_ledger} n_chunks={n_chunks}")
        )

    sparse: dict[str, tuple[str, str]] = {}
    n_vid = 0
    n_col = 0
    for tid, vid, content, col in conn.execute(
        f"SELECT text_id, vector_id, content, collection FROM {table} WHERE corpus_id = ?",
        (corpus_id,),
    ):
        sparse[tid] = (vid, content)
        if col != collection:
            n_col += 1
        if make_vector_id(tid, model) != vid:
            n_vid += 1
    if n_col:
        issues.append(Issue("collection", corpus_id, f"{n_col} 行 collection 列 ≠ 表名 {collection}"))
    if n_vid:
        issues.append(Issue("vector_id", corpus_id, f"{n_vid} 行 vector_id 复算不一致"))

    chunk_collections = {str(c.get("collection") or "") for c in chunks}
    if chunk_collections != {collection}:
        issues.append(
            Issue(
                "chunk_collection",
                corpus_id,
                f"text_chunk collection={sorted(chunk_collections)} ≠ 表 {collection}",
            )
        )

    slice_ids = {str(c.get("text_id") or "") for c in chunks}
    missing = sorted(slice_ids - set(sparse))
    extra = sorted(set(sparse) - slice_ids)
    if missing or extra:
        issues.append(
            Issue(
                "id_set",
                corpus_id,
                f"切片有sparse无={len(missing)}{_examples(missing)} "
                f"sparse有切片无={len(extra)}{_examples(extra)}",
            )
        )

    if mode == "full":
        n_content = 0
        n_tid = 0
        for chunk in chunks:
            tid = str(chunk.get("text_id") or "")
            if tid in sparse:
                want_content = tokenize(retrieval_text(chunk), userdict=userdict)
                if sparse[tid][1] != want_content:
                    n_content += 1
            body = str(chunk.get("text") or "")
            digest = content_hash(body)
            want_tid = make_text_id(
                corpus_id,
                str(chunk.get("unit_id") or ""),
                int(chunk.get("chunk_index") or 0),
                digest,
            )
            if want_tid != tid:
                n_tid += 1
        if n_content:
            issues.append(Issue("content", corpus_id, f"{n_content} 块 content 与分词复算不一致"))
        if n_tid:
            issues.append(Issue("text_id", corpus_id, f"{n_tid} 块 text_id 与 corpus/unit/index/hash 复算不一致"))

    return issues


def sparse_orphan_issues(
    conn: sqlite3.Connection,
    *,
    manifest_by_cid: dict[str, dict],
    tables: set[str],
) -> list[Issue]:
    """库有、账本无：表内 corpus_id 不在 sparse_manifest，或落在非账本声明的表。只报告不删。"""
    issues: list[Issue] = []
    for raw in sorted(tables):
        table = sparse_table(raw)
        for (cid,) in conn.execute(f"SELECT DISTINCT corpus_id FROM {table}"):
            rec = manifest_by_cid.get(str(cid or ""))
            if rec is None:
                issues.append(
                    Issue("orphan_row", str(cid), f"表 {table} 有行但 sparse_manifest 无")
                )
                continue
            want = str(rec.get("collection") or "")
            if want != table:
                issues.append(
                    Issue(
                        "orphan_row",
                        str(cid),
                        f"表 {table} 有行但账本 collection={want}",
                    )
                )
    return issues


def run_sparse(
    *,
    repo: Path,
    all_docs: bool,
    group: str | None,
    corpus: str | None,
    mode: str,
) -> list[Issue]:
    recipe = resolve_recipe(repo=repo)
    sealed = recipe_path(recipe.index_id, repo=repo)
    issues: list[Issue] = []
    if not sealed.is_file():
        issues.append(Issue("recipe_unsealed", recipe.index_id, f"{sealed} 不存在"))
        return issues
    old = json.loads(sealed.read_text(encoding="utf-8")).get("fingerprint")
    if old != recipe.fingerprint:
        issues.append(
            Issue("recipe", recipe.index_id, f"已封印 {old} ≠ 现配置 {recipe.fingerprint}")
        )
        return issues

    db_path = repo / recipe.sparse["db"]
    if not db_path.is_file():
        issues.append(Issue("missing_db", recipe.index_id, f"{db_path} 不存在"))
        return issues
    conn = sqlite3.connect(db_path.resolve().as_uri() + "?mode=ro", uri=True)
    try:
        tables = _sparse_tables(conn)

        mf_rows = _by_id(read_jsonl(sparse_manifest_path(recipe.index_id, repo=repo)))
        manifest_colls = {str(r.get("collection") or "") for r in mf_rows.values()}
        if tables != manifest_colls:
            only_t = sorted(tables - manifest_colls)
            only_m = sorted(manifest_colls - tables)
            issues.append(
                Issue(
                    "table_set",
                    recipe.index_id,
                    f"表有manifest无={len(only_t)}{_examples(only_t)} "
                    f"manifest有表无={len(only_m)}{_examples(only_m)}",
                )
            )

        slice_rows = _by_id(read_jsonl(default_vector_manifest(repo)))
        scope = resolve_embed(all_docs=all_docs, group=group, corpus=corpus, repo=repo)
        vector_root = repo / "vector"
        model = recipe.dense["model"]
        userdict = repo / recipe.sparse["userdict"]

        for doc in scope.to_process:
            cid = doc.corpus_id
            rec = mf_rows.get(cid)
            if rec is None:
                issues.append(Issue("missing_manifest", cid, "已切片但未入 sparse_manifest"))
                continue
            collection = str(rec.get("collection") or "")
            if collection not in tables:
                issues.append(Issue("missing_table", cid, collection))
                continue
            text_path = vector_root / doc.text_rel
            if not text_path.is_file():
                issues.append(Issue("missing_text", cid, f"{doc.text_rel} 不存在"))
                continue
            chunks = _load_text_chunks(text_path)
            n_chunks = int(slice_rows.get(cid, {}).get("n_chunks") or 0)
            if len(chunks) != n_chunks:
                issues.append(
                    Issue("slice_count", cid, f"text_chunk={len(chunks)} n_chunks={n_chunks}")
                )
            issues.extend(
                sparse_corpus_issues(
                    conn,
                    corpus_id=cid,
                    collection=collection,
                    n_ledger=int(rec.get("n_rows") or 0),
                    chunks=chunks,
                    model=model,
                    mode=mode,
                    userdict=userdict,
                )
            )

        if all_docs:
            scan_tables = tables
        elif group:
            scan_tables = {
                str(mf_rows[doc.corpus_id]["collection"])
                for doc in scope.to_process
                if doc.corpus_id in mf_rows and mf_rows[doc.corpus_id].get("collection")
            } & tables
        else:
            scan_tables = set()
        if scan_tables:
            issues.extend(
                sparse_orphan_issues(
                    conn, manifest_by_cid=mf_rows, tables=scan_tables
                )
            )

        return issues
    finally:
        conn.close()


def main_sparse(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(
        description="稀疏 FTS5 巡检。只读；不写库。范围：--all / --group / --corpus。"
    )
    _add_scope(p)
    args = p.parse_args(argv)
    repo = args.repo or ROOT
    try:
        issues = run_sparse(
            repo=repo,
            all_docs=args.all,
            group=args.group,
            corpus=args.corpus,
            mode=args.mode,
        )
        n_docs = len(
            resolve_embed(
                all_docs=args.all, group=args.group, corpus=args.corpus, repo=repo
            ).to_process
        )
    except (
        ScopeError,
        IndexRecipeError,
        OSError,
        ValueError,
        json.JSONDecodeError,
        sqlite3.Error,
    ) as exc:
        print(f"[sparse-patrol] {exc}", file=sys.stderr)
        return 2
    return _print_issues("sparse-patrol", issues, mode=args.mode, docs=n_docs)
