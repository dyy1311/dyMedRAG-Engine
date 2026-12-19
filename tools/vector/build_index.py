#!/usr/bin/env python3
"""build_index — 把已嵌入 text_chunk 灌入 Qdrant（稠密点）。

范围互斥（必选其一）；全集是 vector/embed_manifest.jsonl（已嵌入篇）：
  --all              全部已嵌入篇
  --group <group>    按 ingest 组
  --new-only         增量（new_one）：尚未在 vector/qdrant_manifest.jsonl 登记的篇
  --corpus <id>      单篇（corpus_id）

普通预演不连接 Qdrant。--resume-dense 预演只读远端，--apply 才补点。
已有篇在独占副本用 --corpus ID --replace，回读通过再按编号差集清理。
不改 corpus/、chunk/、切片 jsonl、embed jsonl。
"""
from __future__ import annotations

import argparse
import json
import sqlite3
import sys
import threading
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import yaml

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from tools.vector.build_chunks import upsert_manifest  # noqa: E402
from tools.vector.index_recipe import (  # noqa: E402
    IndexRecipe,
    IndexRecipeError,
    physical_collection,
    qdrant_manifest_path,
    recipe_path,
    resolve as resolve_recipe,
    sparse_manifest_path,
    verify_or_seal,
)
from tools.vector import patrol  # noqa: E402
from tools.vector.scope import (  # noqa: E402
    IndexDoc,
    ScopeError,
    default_vector_manifest,
    read_jsonl,
    file_sha256,
    format_plan,
    resolve_index,
)
from tools.vector.store import (  # noqa: E402
    UPSERT_BATCH,
    QdrantHttp,
    StoreError,
)

_REQUIRED = (
    "record_type",
    "text_id",
    "vector_id",
    "embedding_model",
    "layer",
    "collection",
    "subject",
    "source_type",
    "reference_role",
    "license",
    "license_status",
)
_SKIP_EMPTY = ("system_ids", "topic_ids")


def coerce_year(value: Any) -> int | None:
    """year → 整数或空。空串/None 记空；非整数直接失败。"""
    if value is None:
        return None
    if isinstance(value, bool):
        raise ValueError(f"year 不能是 bool: {value!r}")
    if isinstance(value, int):
        return value
    if isinstance(value, str):
        text = value.strip()
        if not text:
            return None
        if text.isdigit() or (text.startswith("-") and text[1:].isdigit()):
            return int(text)
        raise ValueError(f"year 非整数: {value!r}")
    raise ValueError(f"year 类型非法: {type(value).__name__}")


def registry_names(*, repo: Path) -> set[str]:
    """rag_config.collections 展开后的合法物理名（含 reserved；有点才建）。"""
    rag = yaml.safe_load((repo / "rag_config.yaml").read_text(encoding="utf-8"))
    corpus = yaml.safe_load((repo / "corpus_config.yaml").read_text(encoding="utf-8"))
    collections = rag.get("collections") or {}
    diseases = list(corpus.get("disease_spectra") or [])
    names: set[str] = set()
    for item in collections.get("l1") or []:
        names.add(str(item["name"]))
    for key in ("l2", "l3", "l4"):
        rec = collections.get(key) or {}
        if rec.get("name"):
            names.add(str(rec["name"]))
    for key in ("l5", "l6"):
        rec = collections.get(key) or {}
        pattern = rec.get("pattern")
        if not pattern:
            continue
        for disease in diseases:
            names.add(str(pattern).format(disease=disease))
    return names


def project_payload(row: dict, *, corpus_id: str, index_id: str) -> dict:
    """过滤投影：补 corpus_id / index_id；year 整数或省略；空 system/topic 不写。"""
    missing = [k for k in _REQUIRED if not row.get(k)]
    if missing:
        raise ValueError(f"点缺字段 {missing}")
    if row["record_type"] != "text_chunk":
        raise ValueError(f"record_type={row['record_type']!r}，本轮只灌 text_chunk")
    existing = row.get("corpus_id")
    if existing not in (None, "", corpus_id):
        raise ValueError(f"点内 corpus_id={existing!r} 与篇 {corpus_id!r} 不一致")
    payload = {
        "record_type": row["record_type"],
        "text_id": row["text_id"],
        "embedding_model": row["embedding_model"],
        "layer": row["layer"],
        "collection": row["collection"],
        "subject": row["subject"],
        "source_type": row["source_type"],
        "reference_role": row["reference_role"],
        "license": row["license"],
        "license_status": row["license_status"],
        "corpus_id": corpus_id,
        "index_id": index_id,
    }
    year = coerce_year(row.get("year"))
    if year is not None:
        payload["year"] = year
    for key in _SKIP_EMPTY:
        val = row.get(key)
        if val:
            payload[key] = val
    return payload


def qdrant_point(
    row: dict,
    *,
    corpus_id: str,
    index_id: str,
    model: str,
    dim: int,
    allowed: set[str],
) -> dict:
    if row.get("embedding_model") != model:
        raise ValueError(
            f"embedding_model={row.get('embedding_model')!r} ≠ 槽 {model!r}"
        )
    vec = row.get("embedding")
    if not isinstance(vec, list) or len(vec) != dim:
        n = len(vec) if isinstance(vec, list) else type(vec).__name__
        raise ValueError(f"维数 {n} ≠ {dim}")
    collection = str(row.get("collection") or "")
    if collection not in allowed:
        raise ValueError(f"collection={collection!r} 不在 rag_config.collections")
    payload = project_payload(row, corpus_id=corpus_id, index_id=index_id)
    return {
        "id": str(row["vector_id"]),
        "vector": [float(x) for x in vec],
        "payload": payload,
        "collection": collection,
    }


def read_points(
    path: Path,
    *,
    corpus_id: str,
    index_id: str,
    model: str,
    dim: int,
    allowed: set[str],
    target: list[dict] | None,
) -> tuple[str, int]:
    """逐点校验并计数。预演不保留向量，写入时先收齐整篇再操作远端。"""
    if not path.is_file():
        raise FileNotFoundError(f"embed jsonl 不存在: {path}")
    count = 0
    collection = None
    with path.open(encoding="utf-8") as fh:
        for i, line in enumerate(fh, 1):
            if not line.strip():
                continue
            row = json.loads(line)
            point = qdrant_point(
                row,
                corpus_id=corpus_id,
                index_id=index_id,
                model=model,
                dim=dim,
                allowed=allowed,
            )
            coll = point.pop("collection")
            if collection is None:
                collection = coll
            elif coll != collection:
                raise ValueError(f"第 {i} 行 collection={coll} ≠ {collection}")
            if target is not None:
                target.append(point)
            count += 1
    if collection is None:
        raise ValueError("embed jsonl 无点")
    return collection, count


def _load_doc(
    repo: Path, recipe: IndexRecipe, allowed: set[str], doc: IndexDoc, *, target: list[dict] | None,
) -> dict:
    """普通装载、换版与续跑共用同一份文件检查和账本投影。"""
    model = recipe.dense["model"]
    dim = int(recipe.dense["dim"])
    vector_root = repo / "vector"
    index_id = recipe.index_id
    path = vector_root / doc.embed_rel
    if doc.text_sha256 and (
        not doc.text_rel or file_sha256(vector_root / doc.text_rel) != doc.text_sha256
    ):
        raise ValueError("切片和嵌入版本不符，请核对并重跑 build_embed")
    embed_sha = file_sha256(path)
    if doc.embed_sha256 and doc.embed_sha256 != embed_sha:
        raise ValueError("嵌入文件与清单不符，请核对 build_embed 产物")
    collection, count = read_points(
        path,
        target=target,
        corpus_id=doc.corpus_id,
        index_id=index_id,
        model=model,
        dim=dim,
        allowed=allowed,
    )
    if file_sha256(path) != embed_sha:
        raise ValueError("载入期间嵌入文件发生变化，请重新运行 build_index")
    qname = physical_collection(index_id, collection)
    row = {
        "corpus_id": doc.corpus_id,
        "layer": doc.layer,
        "group": doc.group,
        "index_id": index_id,
        "collection": collection,
        "qdrant_collection": qname,
        "n_points": count,
        "embed_sha256": embed_sha,
        "embedding_model": model,
        "dim": dim,
        "distance": recipe.dense["distance"],
    }
    # 行号或来源变化时，向量字节可能相同，定位用的切片指纹仍必须更新。
    if doc.text_sha256:
        row["text_sha256"] = doc.text_sha256
    return row


def _replacement_source(repo: Path, manifest: Path, doc: IndexDoc, index_id: str) -> dict:
    """只允许已封印的同篇替换。源文件和登记不完整时不能据此决定删除范围。"""
    if not recipe_path(index_id, repo=repo).is_file():
        raise ValueError("换版缺少已封印配方")
    cid = doc.corpus_id
    rows = read_jsonl(manifest)
    ids = [r.get("corpus_id") for r in rows]
    if not all(ids) or len(ids) != len(set(ids)) or cid not in ids:
        raise ValueError("稠密账本缺篇或篇号重复")
    old = rows[ids.index(cid)]
    slices = [r for r in read_jsonl(default_vector_manifest(repo)) if r.get("corpus_id") == cid]
    if (len(slices) != 1 or not doc.text_sha256 or not doc.embed_sha256
            or slices[0].get("text_path") != doc.text_rel
            or slices[0].get("text_sha256") != doc.text_sha256):
        raise ValueError("换版需唯一切片和完整的正文、嵌入指纹")
    issues = patrol.run_embed(repo=repo, corpus=cid, all_docs=False, group=None, mode="full")
    if issues:
        raise ValueError(f"换版嵌入巡检失败: {issues[0].code} {issues[0].detail}")
    return old


def _check_free_ids(client: QdrantHttp, name: str, ids: list[str]) -> None:
    by_id = {"must": [{"has_id": ids}]}
    if next(iter(client.scroll(name, payload_filter=by_id)), None) is not None:
        raise ValueError("新点号已被占用，停止覆盖")


def _replace_points(
    client: QdrantHttp, qname: str, points: list[dict], cid: str, index_id: str,
) -> None:
    """单写者副本。重试时以本篇实际点集为准，旧点仅在新点回读通过后清理。"""
    expected = {p["id"]: p for p in points}
    scope = [{"key": k, "match": {"value": v}} for k, v in (
        ("corpus_id", cid), ("index_id", index_id))]
    if len(expected) != len(points):
        raise ValueError("换版有重复点号")

    def read_book(*, verify: bool) -> set[str]:
        found = set()
        for point in client.scroll(qname, payload_filter={"must": scope}, with_vector=verify):
            pid = point["id"]
            payload = point["payload"]
            if (not pid or pid in found or payload.get("corpus_id") != cid
                    or payload.get("index_id") != index_id):
                raise ValueError("远端点号重复或归属异常")
            found.add(pid)
            if verify and pid in expected:
                vector = patrol._as_vector(point.get("vector"))
                if (payload != expected[pid]["payload"] or vector is None
                        or patrol._vec_changed(vector, expected[pid]["vector"])):
                    raise ValueError("换版回读载荷或向量不符")
        return found

    before = read_book(verify=False)
    if not before:
        raise ValueError("目标无该篇旧点，请核对实例和版本")
    # Qdrant 点号在集合中唯一，upsert 之前排除已被别篇占用的编号。
    added = sorted(expected.keys() - before)
    for i in range(0, len(added), UPSERT_BATCH):
        _check_free_ids(client, qname, added[i:i + UPSERT_BATCH])
    for i in range(0, len(points), UPSERT_BATCH):
        client.upsert(qname, points[i:i + UPSERT_BATCH])
    found = read_book(verify=True)
    if found != before | expected.keys():
        raise ValueError("换版回读缺点或出现未知点，未清理")
    stale = sorted(before - expected.keys())
    for i in range(0, len(stale), UPSERT_BATCH):
        client.delete_filter(qname, {"must": [*scope, {"has_id": stale[i:i + UPSERT_BATCH]}]})
    if stale and read_book(verify=True) != expected.keys():
        raise ValueError("旧点清理后回读不符，请核对并重试该篇")
    print(f"  replace  {cid}  before={len(before)} removed={len(stale)} after={len(expected)}")


def _check_dense_points(client: QdrantHttp, name: str, cid: str, points: list[dict]) -> set[str]:
    """读取这一篇实际点，不接受相同点号下的不同载荷或向量。"""
    expected = {p["id"]: p for p in points}
    if len(expected) != len(points):
        raise ValueError(f"{cid} 有重复点号")
    seen = set()
    for point in client.scroll(name, payload_filter=patrol._corpus_filter(cid), with_vector=True):
        pid = point["id"]
        if pid in seen or pid not in expected:
            raise ValueError(f"{cid} 有未知或重复点号")
        vector = patrol._as_vector(point.get("vector"))
        if (point.get("payload") != expected[pid]["payload"] or vector is None
                or patrol._vec_changed(vector, expected[pid]["vector"])):
            raise ValueError(f"{cid} 远端载荷或向量不符，禁止覆盖")
        seen.add(pid)
    return seen


def _resume_plan(repo: Path, recipe: IndexRecipe, allowed: set[str]):
    """先验证整批本地输入和账本，避免后篇冲突时前篇已经写入。"""
    issues, docs = patrol.restore_local_issues(repo, recipe, after_sparse=True, allow_dense=True)
    if issues:
        raise ValueError(f"{issues[0].corpus_id} {issues[0].detail}")
    iid = recipe.index_id
    manifest = qdrant_manifest_path(iid, repo=repo)
    if manifest.is_symlink() or (manifest.exists() and not manifest.is_file()):
        raise ValueError("稠密账本须为独立文件")
    registered = {}
    for record in read_jsonl(manifest):
        cid = record.get("corpus_id") if isinstance(record, dict) else None
        if cid not in docs or cid in registered:
            raise ValueError("稠密账本篇号有误或重复")
        registered[cid] = record
    if manifest.exists() and not registered:
        raise ValueError("稠密账本为空，先核实中断现场")

    scope = resolve_index(all_docs=True, repo=repo, index_id=iid)
    sparse = {r["corpus_id"]: r for r in read_jsonl(sparse_manifest_path(iid, repo=repo))}
    plan = []
    for doc in scope.to_process:
        cid = doc.corpus_id
        row = _load_doc(repo, recipe, allowed, doc, target=None)
        if row["collection"] != sparse[cid]["collection"] or row["n_points"] != doc.n_vectors:
            raise ValueError(f"{cid} 稠密与稀疏集合或点数不符")
        if cid in registered and any(registered[cid].get(k) != v for k, v in row.items()):
            raise ValueError(f"{cid} 已登记稠密版本不符")
        plan.append((doc, row))
    return plan, registered


def _resume_dense(repo: Path, recipe: IndexRecipe, *, apply: bool) -> None:
    """独占恢复副本。全批预检结束前不得写入，向量按篇读取。"""
    allowed = registry_names(repo=repo)
    plan, registered = _resume_plan(repo, recipe, allowed)
    manifest = qdrant_manifest_path(recipe.index_id, repo=repo)
    collections = {row["qdrant_collection"] for _, row in plan}
    client = QdrantHttp(repo=repo)
    client.health()
    live = set(client.list_collection_names())
    if not live:
        raise ValueError("稠密目标为空，请核对实例并执行 --after-sparse")
    if live - collections:
        raise ValueError("目标含交付范围以外的集合")
    unfinished = {}
    for name in live:
        info = client.collection_info(name) or {}
        cfg = ((info.get("config") or {}).get("params") or {}).get("vectors") or {}
        if cfg.get("size") != recipe.dense["dim"] or str(cfg.get("distance")).lower() != "cosine":
            raise ValueError(f"{name} 集合维数或距离不符")

        if fields := client.missing_payload_indexes(info):
            unfinished[name] = fields
            print(f"  incomplete-index {name} fields={sorted(fields)}")

    pending = []
    verified = {name: set() for name in live}
    for doc, row in plan:
        cid, name = doc.corpus_id, row["qdrant_collection"]
        seen = set()
        if name in live:
            points = []
            if _load_doc(repo, recipe, allowed, doc, target=points) != row:
                raise ValueError(f"{cid} 预检期间本地文件变化")
            seen = _check_dense_points(client, name, cid, points)
            if verified[name] & seen:
                raise ValueError(f"{name} 有跨篇重复点号")
            verified[name].update(seen)
        missing = row["n_points"] - len(seen)
        if cid in registered:
            if missing:
                raise ValueError(f"{cid} 已有登记但远端缺点")
            action = "verified"
        else:
            action = "fill" if missing else "ledger-only"
            pending.append((doc, row, seen))
        print(f"  {action} {cid} present={len(seen)} missing={missing}")

    # 按篇过滤会漏掉缺少归属、错篇或来自其他批次的点。再核对集合全体点号。
    for name, ids in verified.items():
        remaining = ids.copy()
        for point in client.scroll(name, with_payload=False):
            if point["id"] not in remaining:
                raise ValueError(f"{name} 存在未核实点，停止续跑")
            remaining.remove(point["id"])
        if remaining:
            raise ValueError(f"{name} 预检期间点集变化")
    for name in unfinished:
        if verified[name]:
            raise ValueError(f"{name} 已有点但字段索引不完整，停止续跑")
    if not apply:
        return
    for name, fields in unfinished.items():
        client.ensure_payload_indexes(name, fields=fields)
        if client.missing_payload_indexes(client.collection_info(name) or {}):
            raise ValueError(f"{name} 字段索引尚未就绪")

    for doc, row, seen in pending:
        cid, name = doc.corpus_id, row["qdrant_collection"]
        points = []
        if _load_doc(repo, recipe, allowed, doc, target=points) != row:
            raise ValueError(f"{cid} 预检后本地文件变化")
        if name not in live:
            client.ensure_collection(name, recipe.dense["dim"])
            if client.missing_payload_indexes(client.collection_info(name) or {}):
                raise ValueError(f"{name} 字段索引尚未就绪")
            live.add(name)
        missing = [p for p in points if p["id"] not in seen]
        for i in range(0, len(missing), UPSERT_BATCH):
            batch = missing[i:i + UPSERT_BATCH]
            _check_free_ids(client, name, [p["id"] for p in batch])
            client.upsert(name, batch)
        if len(_check_dense_points(client, name, cid, points)) != len(points):
            raise ValueError(f"{cid} 回读缺点，未登记")
        row["updated_at"] = datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds")
        upsert_manifest(manifest, row)
        print(f"  resumed {cid} wrote={len(missing)} registered={len(points)}")


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        allow_abbrev=False,
        description=(
            "稠密灌库。范围互斥："
            "--all / --group / --new-only(new_one) / --corpus（corpus_id）。"
            "普通预演不连 Qdrant，--resume-dense 读取远端。--apply 才写。"
        )
    )
    scope = p.add_mutually_exclusive_group(required=True)
    scope.add_argument("--all", action="store_true", help="全部已嵌入篇")
    scope.add_argument(
        "--group",
        metavar="GROUP",
        help="按 ingest 组，如 l1_anatomy、l5_literature",
    )
    scope.add_argument(
        "--new-only",
        action="store_true",
        help="增量（new_one）：尚未在 vector/qdrant_manifest.jsonl 登记的篇",
    )
    scope.add_argument("--corpus", action="append", metavar="ID", help="单篇 corpus_id，只能指定一次")
    p.add_argument("--resume-dense", action="store_true",
                   help="仅限独占装载副本，稀疏已完成且稠密写入中断。--all 串行核对远端并补缺")
    p.add_argument("--replace", action="store_true", help="独占副本内换版已登记单篇，核验新点后移除旧点")
    mode = p.add_mutually_exclusive_group()
    mode.add_argument("--dry-run", action="store_true", help="只出计划（默认，稠密续跑需要读取 Qdrant）")
    mode.add_argument("--apply", action="store_true", help="upsert 到 Qdrant 并写账本")
    p.add_argument(
        "--workers",
        type=int,
        default=1,
        help="文档级并发（默认 1=串行；账本在线程外串行 upsert）",
    )
    p.add_argument(
        "--repo",
        type=Path,
        default=None,
        help=argparse.SUPPRESS,
    )
    return p


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    if args.resume_dense and (not args.all or args.replace or args.workers != 1):
        print("[usage] --resume-dense 仅限 --all 串行装载，不能换版", file=sys.stderr)
        return 2
    if args.corpus and len(args.corpus) != 1:
        print("[usage] --corpus 只能指定一次", file=sys.stderr)
        return 2
    corpus = args.corpus[0] if args.corpus else None
    repo = args.repo or ROOT
    try:
        recipe = resolve_recipe(repo=repo)
        if not args.resume_dense:
            # 续跑在 restore_local_issues 中完整核对配方，不接受缺失的封印。
            verify_or_seal(recipe, repo=repo, apply=False)
    except IndexRecipeError as exc:
        print(f"[index] {exc}", file=sys.stderr)
        return 2
    print(recipe.summary())

    if args.resume_dense:
        try:
            _resume_dense(repo, recipe, apply=args.apply)
        except (OSError, ValueError, TypeError, KeyError, StoreError, IndexRecipeError, sqlite3.Error,
                yaml.YAMLError) as exc:
            print(f"[resume-dense] {exc}", file=sys.stderr)
            return 1
        return 0

    try:
        scope = resolve_index(
            all_docs=args.all,
            group=args.group,
            new_only=args.new_only,
            corpus=corpus,
            index_id=recipe.index_id,
            repo=repo,
        )
    except ScopeError as exc:
        print(f"[usage] {exc}", file=sys.stderr)
        return 2

    print(format_plan(scope))
    apply = bool(args.apply)
    workers = max(1, args.workers)
    manifest_path = qdrant_manifest_path(recipe.index_id, repo=repo)
    docs = list(scope.to_process)
    allowed = registry_names(repo=repo)
    dim = int(recipe.dense["dim"])
    index_id = recipe.index_id
    prefix = f"{index_id}__"

    old = None
    if args.replace:
        if not corpus or len(docs) != 1:
            print("[usage] --replace 必须以 --corpus 唯一选中已登记篇", file=sys.stderr)
            return 2
        try:
            old = _replacement_source(repo, manifest_path, docs[0], index_id)
        except (OSError, ValueError, KeyError, TypeError, ScopeError, IndexRecipeError) as exc:
            print(f"[replace] {exc}", file=sys.stderr)
            return 1

    client = None
    created: set[str] = set()
    lock = threading.Lock()
    if apply:
        try:
            client = QdrantHttp(repo=repo)
            client.health()
            sealed = recipe_path(index_id, repo=repo)
            existing = client.list_collection_names()
            if any(n.startswith(prefix) for n in existing) and not sealed.is_file():
                raise IndexRecipeError(
                    f"Qdrant 已有 {prefix}* collection，但 recipe.json 不在，禁止猜版本"
                )
            verify_or_seal(recipe, repo=repo, apply=True)
        except (StoreError, IndexRecipeError) as exc:
            print(f"[store] {exc}", file=sys.stderr)
            return 1

    def ensure(name: str) -> None:
        assert client is not None
        with lock:
            if name in created:
                return
            client.ensure_collection(name, dim)
            created.add(name)

    def work(doc):
        try:
            points = []
            row = _load_doc(repo, recipe, allowed, doc, target=points if apply else None)
            collection, count = row["collection"], row["n_points"]
            qname = row["qdrant_collection"]
            if old is not None and (old.get("index_id") != index_id
                                    or old.get("qdrant_collection") != qname
                                    or old.get("collection") != collection):
                raise ValueError("换版禁止跨索引或集合")
            if not apply:
                return ("dry", doc.corpus_id, None, count, collection, None)
            assert client is not None
            if old is not None:
                _replace_points(client, qname, points, doc.corpus_id, index_id)
            else:
                ensure(qname)
                for i in range(0, len(points), UPSERT_BATCH):
                    client.upsert(qname, points[i : i + UPSERT_BATCH])
            row["updated_at"] = datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds")
            if old is not None and all(old.get(k) == v for k, v in row.items() if k != "updated_at"):
                # 即使本次补齐了远端点，等价登记也应保留已链接的正文和 Wiki 指纹。
                return ("verified", doc.corpus_id, None, len(points), collection, None)
            return ("ok", doc.corpus_id, row, len(points), collection, None)
        except Exception as exc:  # noqa: BLE001 — CLI 汇总报错
            return ("fail", doc.corpus_id, None, 0, None, str(exc))

    if workers > 1 and apply and len(docs) > 1:
        from concurrent.futures import ThreadPoolExecutor

        with ThreadPoolExecutor(max_workers=min(workers, len(docs))) as pool:
            produced = list(pool.map(work, docs))
    else:
        produced = [work(doc) for doc in docs]

    ok = 0
    fail = 0
    for status, cid, row, n, collection, err in produced:
        if status == "fail":
            print(f"  fail     {cid}  {err}", file=sys.stderr)
            fail += 1
            continue
        if status == "verified":
            print(f"  verified {cid}  points={n} 已有稠密登记一致")
        elif status == "ok":
            try:
                upsert_manifest(manifest_path, row)
            except (OSError, ValueError, KeyError) as exc:
                print(f"  fail     {cid}  远端已写入，账本更新失败: {exc}", file=sys.stderr)
                fail += 1
                continue
            print(
                f"  wrote    {cid}  collection={row['qdrant_collection']} points={row['n_points']}"
            )
        else:
            qname = physical_collection(index_id, collection) if collection else None
            print(f"  dry-run  {cid}  collection={qname} points={n}")
        ok += 1
    print(f"[{'apply' if apply else 'dry-run'}] ok={ok} fail={fail}")
    return 1 if fail else 0


if __name__ == "__main__":
    sys.exit(main())
