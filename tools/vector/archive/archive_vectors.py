#!/usr/bin/env python3
"""archive_vectors.py — 按 corpus_id 归档向量账本，并把上游哈希接到账本上。

口径与 chunk 的 `archive_blocks` 同一套，不另起语义：
  1. 归档记录 → `vector/archive/archive_manifest.jsonl`（总账）
  2. 文件 → `vector/archive/files/{corpus_id}/text.jsonl` 与 `unit.jsonl`
  3. 从现行层四本账删行，并删现行层 text/unit/embed 文件，保持干净
  4. `--verify` 核对：总账能对上文件字节，这些 corpus_id 已不在现行层

稠密池、稀疏池默认不写。生产 Qdrant 与 sparse.sqlite 默认不删，只有
`--drop-live` 才动。总账里已有该篇时，再 `--apply` 只清现行层残留
（embed 孤儿、账本悬空行），不重写归档账。

`--link-hash` 给仍在库里的篇补上可核对的文件哈希和 chunk 指针：
  input_sha256 / blocks_sha256 / a11_sha256 来自 chunk/manifest.jsonl
  text_sha256 / unit_sha256 / embed_sha256 是对应文件的字节 sha256
缺 chunk 行或文件就整篇不写这些字段，并退出码 1。不填空值。

用法（仓库根，默认不写盘）：
  python -m tools.vector.archive.archive_vectors --corpus <corpus_id>
  python -m tools.vector.archive.archive_vectors --corpus <corpus_id> --apply
  python -m tools.vector.archive.archive_vectors --corpus <corpus_id> --apply --dense-pool --sparse-pool --drop-live
  python -m tools.vector.archive.archive_vectors --link-hash
  python -m tools.vector.archive.archive_vectors --link-hash --apply
  python -m tools.vector.archive.archive_vectors --verify
"""
from __future__ import annotations

import argparse
import json
import sqlite3
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT))

from tools.vector.archive.archive_pool import (  # noqa: E402
    PoolInactive,
    dense_enabled,
    put_dense_embed,
    put_sparse_rows,
    sparse_enabled,
)
from tools.vector.index_recipe import (  # noqa: E402
    qdrant_manifest_path,
    resolve as resolve_recipe,
    sparse_manifest_path,
    sparse_table,
)
from tools.vector.scope import (  # noqa: E402
    default_embed_manifest,
    file_sha256 as _sha256,
    default_vector_manifest,
    read_jsonl,
)
from tools.vector.store import QdrantHttp  # noqa: E402


def _now() -> str:
    return datetime.now(timezone(timedelta(hours=8))).isoformat(timespec="seconds")


def _write_jsonl(path: Path, rows: list[dict]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    text = "".join(json.dumps(row, ensure_ascii=False) + "\n" for row in rows)
    path.write_text(text, encoding="utf-8")


def _drop_rows(path: Path, corpus_id: str) -> dict | None:
    rows = read_jsonl(path) if path.exists() else []
    kept = [row for row in rows if str(row.get("corpus_id")) != corpus_id]
    found = next((row for row in rows if str(row.get("corpus_id")) == corpus_id), None)
    if found is not None and len(kept) != len(rows):
        _write_jsonl(path, kept)
    return found


def archive_manifest_path(repo: Path) -> Path:
    return repo / "vector" / "archive" / "archive_manifest.jsonl"


def _archive_index(repo: Path) -> dict[str, dict]:
    """归档总账：corpus_id → 记录。"""
    path = archive_manifest_path(repo)
    if not path.exists():
        return {}
    return {str(row["corpus_id"]): row for row in read_jsonl(path) if row.get("corpus_id")}


def _live_ledger_paths(repo: Path) -> dict[str, Path]:
    recipe = resolve_recipe(repo=repo)
    return {
        "vector/manifest": default_vector_manifest(repo),
        "embed_manifest": default_embed_manifest(repo),
        "qdrant_manifest": qdrant_manifest_path(recipe.index_id, repo=repo),
        "sparse_manifest": sparse_manifest_path(recipe.index_id, repo=repo),
    }


def _drop_live_ledgers(repo: Path, corpus_id: str) -> list[str]:
    """从四本现行层账本删该行。已不在则跳过。"""
    dropped = []
    for name, path in _live_ledger_paths(repo).items():
        if _drop_rows(path, corpus_id) is not None:
            dropped.append(name)
    return dropped


def _embed_live_path(repo: Path, embed_row: dict | None) -> Path | None:
    if not embed_row:
        return None
    rel = str(embed_row.get("embed_path") or "")
    if not rel:
        return None
    return repo / "vector" / rel


def _archived_embed_copy(repo: Path, record: dict) -> Path | None:
    """归档侧 embed 副本：稠密池优先，否则 files/embed.jsonl。"""
    dense_rel = ((record.get("pools") or {}).get("paths") or {}).get("dense")
    if dense_rel:
        path = repo / str(dense_rel)
        if path.exists():
            return path
    files_embed = repo / "vector" / "archive" / "files" / str(record.get("corpus_id") or "") / "embed.jsonl"
    if files_embed.exists():
        return files_embed
    return None


def _unlink_live_embed(repo: Path, record: dict) -> str | None:
    """现行层 embed 必须先对上归档副本，再删。返回被删的相对路径。"""
    live = _embed_live_path(repo, record.get("embed_row") if isinstance(record.get("embed_row"), dict) else None)
    if live is None or not live.exists():
        return None
    archived = _archived_embed_copy(repo, record)
    if archived is None:
        raise ValueError(f"{record.get('corpus_id')} 现行层还有 embed，归档侧没有副本")
    if _sha256(live) != _sha256(archived):
        raise ValueError(f"{record.get('corpus_id')} 现行层 embed 与归档副本 sha256 不一致")
    rel = str(live.relative_to(repo))
    live.unlink()
    return rel


def reap_archived(repo: Path, corpus_id: str) -> dict:
    """总账已有归档行：只清现行层残留账本行和文件。不重写归档记录。"""
    record = _archive_index(repo).get(corpus_id)
    if record is None:
        raise ValueError(f"归档总账没有 {corpus_id}")
    dropped = _drop_live_ledgers(repo, corpus_id)
    unlinked = []
    for item in record.get("files") or []:
        origin = str(item.get("origin") or "")
        if not origin:
            continue
        live = repo / origin
        if live.exists():
            live.unlink()
            unlinked.append(origin)
    embed_rel = _unlink_live_embed(repo, record)
    if embed_rel:
        unlinked.append(embed_rel)
    return {"corpus_id": corpus_id, "dropped_ledgers": dropped, "unlinked": unlinked}


def _chunk_index(repo: Path) -> dict[str, dict]:
    path = repo / "chunk" / "manifest.jsonl"
    return {str(row["corpus_id"]): row for row in read_jsonl(path) if row.get("corpus_id")}


def _chunk_row(repo: Path, corpus_id: str) -> dict:
    """活跃 A13 优先。已经出库的篇，哈希在 chunk 归档账保留的 a13 行上。"""
    row = _chunk_index(repo).get(corpus_id)
    if row is not None:
        return row
    arch = repo / "chunk" / "archive" / "archive_manifest.jsonl"
    if arch.exists():
        for record in read_jsonl(arch):
            if str(record.get("corpus_id")) == corpus_id and isinstance(record.get("a13"), dict):
                return record["a13"]
    raise ValueError(f"chunk 活跃账和归档账都没有 {corpus_id}")


def _pointers(chunk: dict, *, text_sha: str | None = None, unit_sha: str | None = None,
              embed_sha: str | None = None) -> dict:
    pointers = {
        "input_sha256": chunk["input_sha256"],
        "blocks_sha256": chunk["blocks_sha256"],
        "a11_sha256": chunk["a11_sha256"],
    }
    if not all(pointers.values()):
        raise ValueError("chunk 行缺少 input_sha256 / blocks_sha256 / a11_sha256")
    if text_sha:
        pointers["text_sha256"] = text_sha
    if unit_sha:
        pointers["unit_sha256"] = unit_sha
    if embed_sha:
        pointers["embed_sha256"] = embed_sha
    return pointers


def link_hash(repo: Path, *, apply: bool) -> list[str]:
    """把 chunk 指针和文件字节哈希写进四本向量账。校验失败时整批不写。"""
    chunk_rows = _chunk_index(repo)
    issues: list[str] = []
    recipe = resolve_recipe(repo=repo)
    vector_path = default_vector_manifest(repo)
    embed_path = default_embed_manifest(repo)
    qdrant_path = qdrant_manifest_path(recipe.index_id, repo=repo)
    sparse_path = sparse_manifest_path(recipe.index_id, repo=repo)
    vector_rows = read_jsonl(vector_path)
    by_vector = {str(row["corpus_id"]): row for row in vector_rows}

    def verify_inputs(row: dict, stage: str, **expected: str) -> None:
        # 老账首次连接时可能尚无指纹。已有指纹代表生成时的输入，不能被补写覆盖。
        for key, actual in expected.items():
            if key in row and row[key] != actual:
                issues.append(f"{row['corpus_id']} {key} 不一致，请核对并重跑 {stage}")

    def file_of(rel: str) -> Path:
        return repo / "vector" / rel

    linked_vector: list[dict] = []
    text_sha_by_id: dict[str, str] = {}
    unit_sha_by_id: dict[str, str] = {}
    for row in vector_rows:
        cid = str(row["corpus_id"])
        chunk = chunk_rows.get(cid)
        text_rel = str(row.get("text_path") or "")
        unit_rel = str(row.get("unit_path") or "")
        text_file = file_of(text_rel)
        unit_file = file_of(unit_rel)
        if chunk is None or not text_file.is_file() or not unit_file.is_file():
            issues.append(f"{cid} 无法连接 chunk 或 text/unit 文件")
            linked_vector.append(row)
            continue
        text_sha = _sha256(text_file)
        unit_sha = _sha256(unit_file)
        try:
            pointers = _pointers(chunk, text_sha=text_sha, unit_sha=unit_sha)
        except ValueError as exc:
            issues.append(f"{cid} {exc}")
            linked_vector.append(row)
            continue
        verify_inputs(row, "build_chunks", text_sha256=text_sha,
                      input_sha256=chunk["input_sha256"], a11_sha256=chunk["a11_sha256"])
        text_sha_by_id[cid] = text_sha
        unit_sha_by_id[cid] = unit_sha
        linked_vector.append({**row, **pointers})

    embed_sha_by_id: dict[str, str] = {}

    def stamp_embed(rows: list[dict]) -> list[dict]:
        out = []
        for row in rows:
            cid = str(row["corpus_id"])
            chunk = chunk_rows.get(cid)
            rel = str(row.get("embed_path") or "")
            embed_file = file_of(rel)
            vector = by_vector.get(cid) or {}
            if (chunk is None or cid not in text_sha_by_id or not embed_file.is_file()):
                issues.append(f"{cid} 无法连接嵌入文件")
                out.append(row)
                continue
            embed_sha = _sha256(embed_file)
            verify_inputs(row, "build_embed", text_sha256=text_sha_by_id[cid], embed_sha256=embed_sha)
            embed_sha_by_id[cid] = embed_sha
            pointers = _pointers(
                chunk,
                text_sha=text_sha_by_id[cid],
                unit_sha=unit_sha_by_id[cid],
                embed_sha=embed_sha,
            )
            out.append({**row, **pointers, "text_path": vector.get("text_path"),
                        "unit_path": vector.get("unit_path")})
        return out

    def stamp_index(rows: list[dict], *, dense: bool) -> list[dict]:
        out = []
        for row in rows:
            cid = str(row["corpus_id"])
            chunk = chunk_rows.get(cid)
            if chunk is None or cid not in text_sha_by_id:
                issues.append(f"{cid} 索引账无法连接 text 哈希")
                out.append(row)
                continue
            embed_sha = embed_sha_by_id.get(cid) if dense else None
            if dense and not embed_sha:
                issues.append(f"{cid} 稠密账缺少嵌入来源，请核对 build_embed")
                out.append(row)
                continue
            if dense:
                verify_inputs(row, "build_index", text_sha256=text_sha_by_id[cid],
                              embed_sha256=embed_sha)
            else:
                verify_inputs(row, "build_sparse", text_sha256=text_sha_by_id[cid])
            pointers = _pointers(chunk, text_sha=text_sha_by_id[cid],
                                 unit_sha=unit_sha_by_id[cid], embed_sha=embed_sha)
            out.append({**row, **pointers})
        return out

    embed_rows = stamp_embed(read_jsonl(embed_path))
    qdrant_rows = stamp_index(read_jsonl(qdrant_path), dense=True) if qdrant_path.exists() else []
    sparse_rows = stamp_index(read_jsonl(sparse_path), dense=False) if sparse_path.exists() else []
    if apply and not issues:
        _write_jsonl(vector_path, linked_vector)
        _write_jsonl(embed_path, embed_rows)
        if qdrant_path.exists():
            _write_jsonl(qdrant_path, qdrant_rows)
        if sparse_path.exists():
            _write_jsonl(sparse_path, sparse_rows)
    return issues


def _drop_live_dense(repo: Path, *, collection: str, corpus_id: str) -> None:
    client = QdrantHttp(repo=repo)
    payload_filter = {"must": [{"key": "corpus_id", "match": {"value": corpus_id}}]}
    client.delete_filter(collection, payload_filter)


def _drop_live_sparse(repo: Path, *, index_id: str, collection: str, corpus_id: str) -> None:
    table = sparse_table(collection)
    path = repo / "vector" / "index" / index_id / "sparse.sqlite"
    with sqlite3.connect(path) as conn:
        conn.execute(f"DELETE FROM {table} WHERE corpus_id = ?", (corpus_id,))
        conn.commit()


def apply_one(repo: Path, corpus_id: str, *, reason: str, dense: bool, sparse: bool,
              drop_live: bool) -> dict:
    chunk = _chunk_row(repo, corpus_id)
    recipe = resolve_recipe(repo=repo)
    vector_row = next(
        (row for row in read_jsonl(default_vector_manifest(repo))
         if str(row.get("corpus_id")) == corpus_id),
        None,
    )
    if vector_row is None:
        raise ValueError(f"vector/manifest 没有 {corpus_id}")
    embed_row = next(
        (row for row in read_jsonl(default_embed_manifest(repo))
         if str(row.get("corpus_id")) == corpus_id),
        None,
    )
    text_src = repo / "vector" / str(vector_row["text_path"])
    unit_src = repo / "vector" / str(vector_row["unit_path"])
    if not text_src.exists() or not unit_src.exists():
        raise ValueError(f"{corpus_id} 缺 text 或 unit 文件")
    dest_dir = repo / "vector" / "archive" / "files" / corpus_id
    dest_dir.mkdir(parents=True, exist_ok=True)
    files = []
    # text 与 unit 文件名都是 {corpus_id}.jsonl，归档目录里必须分开命名
    for src, name in ((text_src, "text.jsonl"), (unit_src, "unit.jsonl")):
        target = dest_dir / name
        target.write_bytes(src.read_bytes())
        files.append({
            "name": name,
            "origin": str(src.relative_to(repo)),
            "archive_path": str(target.relative_to(repo)),
            "sha256": _sha256(target),
        })
    pool = {"dense": None, "sparse": None}
    embed_src = _embed_live_path(repo, embed_row)
    if dense:
        if embed_row is None:
            raise ValueError(f"{corpus_id} 没有嵌入账，不能写入稠密归档池")
        pool["dense"] = put_dense_embed(
            repo, corpus_id=corpus_id, embed_rel=str(embed_row["embed_path"]), enabled=True)
    elif embed_src is not None and embed_src.exists():
        # 池关闭时仍把 embed 收进 files/，与 text/unit 同口径，避免现行层孤儿
        target = dest_dir / "embed.jsonl"
        target.write_bytes(embed_src.read_bytes())
        files.append({
            "name": "embed.jsonl",
            "origin": str(embed_src.relative_to(repo)),
            "archive_path": str(target.relative_to(repo)),
            "sha256": _sha256(target),
        })
    if sparse:
        sparse_row = next(
            (row for row in read_jsonl(sparse_manifest_path(recipe.index_id, repo=repo))
             if str(row.get("corpus_id")) == corpus_id),
            None,
        )
        if sparse_row is None:
            raise ValueError(f"{corpus_id} 没有稀疏账，不能写入稀疏归档池")
        pool["sparse"] = put_sparse_rows(
            repo, corpus_id=corpus_id, collection=str(sparse_row["collection"]),
            index_id=recipe.index_id, enabled=True)
    if drop_live:
        qdrant_row = next(
            (row for row in read_jsonl(qdrant_manifest_path(recipe.index_id, repo=repo))
             if str(row.get("corpus_id")) == corpus_id),
            None,
        )
        if qdrant_row is not None:
            _drop_live_dense(
                repo, collection=str(qdrant_row["qdrant_collection"]), corpus_id=corpus_id)
        if sparse and pool["sparse"]:
            sparse_row = next(
                row for row in read_jsonl(sparse_manifest_path(recipe.index_id, repo=repo))
                if str(row.get("corpus_id")) == corpus_id
            )
            _drop_live_sparse(
                repo, index_id=recipe.index_id, collection=str(sparse_row["collection"]),
                corpus_id=corpus_id)
        elif not sparse:
            sparse_row = next(
                (row for row in read_jsonl(sparse_manifest_path(recipe.index_id, repo=repo))
                 if str(row.get("corpus_id")) == corpus_id),
                None,
            )
            if sparse_row is not None:
                _drop_live_sparse(
                    repo, index_id=recipe.index_id,
                    collection=str(sparse_row["collection"]), corpus_id=corpus_id)
    record = {
        "corpus_id": corpus_id,
        "layer": vector_row.get("layer"),
        "reason": reason,
        "archived_at": _now(),
        "input_sha256": chunk["input_sha256"],
        "blocks_sha256": chunk["blocks_sha256"],
        "a11_sha256": chunk["a11_sha256"],
        "text_sha256": next(item["sha256"] for item in files if item["name"] == "text.jsonl"),
        "unit_sha256": next(item["sha256"] for item in files if item["name"] == "unit.jsonl"),
        "files": files,
        "vector_row": vector_row,
        "embed_row": embed_row,
        "pools": {"dense": dense, "sparse": sparse, "paths": pool},
        "live_index_dropped": drop_live,
    }
    manifest = archive_manifest_path(repo)
    existing = [row for row in (read_jsonl(manifest) if manifest.exists() else [])
                if str(row.get("corpus_id")) != corpus_id]
    existing.append(record)
    _write_jsonl(manifest, existing)
    text_src.unlink()
    unit_src.unlink()
    if embed_src is not None and embed_src.exists():
        embed_src.unlink()
    _drop_live_ledgers(repo, corpus_id)
    return record


def verify(repo: Path) -> list[str]:
    """归档账能对上文件字节，且这些 corpus_id 已不在现行层账本和现行层目录。"""
    issues = []
    manifest = archive_manifest_path(repo)
    if not manifest.exists():
        return []
    live_ids = {}
    for name, path in _live_ledger_paths(repo).items():
        live_ids[name] = {str(row["corpus_id"]) for row in read_jsonl(path) if row.get("corpus_id")}
    for record in read_jsonl(manifest):
        cid = str(record.get("corpus_id") or "")
        for name, ids in live_ids.items():
            if cid in ids:
                issues.append(f"{cid} 仍在 {name}")
        for item in record.get("files") or []:
            path = repo / str(item["archive_path"])
            if not path.exists():
                issues.append(f"{cid} 缺 {item['archive_path']}")
                continue
            if _sha256(path) != item.get("sha256"):
                issues.append(f"{cid} {item['name']} sha256 失配")
            origin = str(item.get("origin") or "")
            if origin and (repo / origin).exists():
                issues.append(f"{cid} 现行层仍有 {origin}")
        embed_live = _embed_live_path(
            repo, record.get("embed_row") if isinstance(record.get("embed_row"), dict) else None)
        if embed_live is not None and embed_live.exists():
            issues.append(f"{cid} 现行层仍有 {embed_live.relative_to(repo)}")
        if not record.get("input_sha256") or not record.get("a11_sha256"):
            issues.append(f"{cid} 归档账缺少上游哈希")
    return issues


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="向量账本归档与哈希接链")
    parser.add_argument("--corpus", action="append", default=[], help="要归档的 corpus_id")
    parser.add_argument("--reason", default="literature_retired")
    parser.add_argument("--link-hash", action="store_true", help="给活跃账本补上游哈希和文件哈希")
    parser.add_argument("--dense-pool", action="store_true", help="打开稠密归档池")
    parser.add_argument("--sparse-pool", action="store_true", help="打开稀疏归档池")
    parser.add_argument("--drop-live", action="store_true",
                        help="从生产 Qdrant 和 sparse.sqlite 删除该篇。默认不碰生产库")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--dry-run", action="store_true")
    mode.add_argument("--apply", action="store_true")
    mode.add_argument("--verify", action="store_true")
    parser.add_argument("--repo", type=Path, default=None)
    args = parser.parse_args(argv)
    repo = args.repo or ROOT
    if args.verify:
        issues = verify(repo)
        for item in issues:
            print(f"[verify] {item}", file=sys.stderr)
        print(f"[verify] {'通过' if not issues else str(len(issues)) + ' 项'}")
        return 1 if issues else 0
    if args.link_hash:
        issues = link_hash(repo, apply=bool(args.apply))
        print(f"[link-hash] {'写盘' if args.apply and not issues else '未写盘'} / 问题 {len(issues)}")
        for item in issues[:20]:
            print(f"  {item}", file=sys.stderr)
        if issues:
            return 1
        if not args.apply:
            print("[dry-run] 哈希可连接，未写账本")
        return 0
    if not args.corpus:
        parser.error("需要 --corpus 或 --link-hash")
    dense = dense_enabled(repo, cli=args.dense_pool)
    sparse = sparse_enabled(repo, cli=args.sparse_pool)
    archived = _archive_index(repo)
    print(f"[plan] dense_pool={dense} sparse_pool={sparse} drop_live={args.drop_live}")
    for cid in args.corpus:
        if cid in archived:
            print(f"[plan] {cid} 已在归档总账，将清现行层残留")
        else:
            print(f"[plan] {cid}")
    if not args.apply:
        print(f"[dry-run] {len(args.corpus)} 篇，不写盘")
        return 0
    try:
        for cid in args.corpus:
            if cid in archived:
                result = reap_archived(repo, cid)
                print(f"[reap] {cid} unlinked={len(result['unlinked'])} "
                      f"dropped={len(result['dropped_ledgers'])}")
            else:
                apply_one(repo, cid, reason=args.reason, dense=dense, sparse=sparse,
                          drop_live=args.drop_live)
                print(f"[apply] {cid}")
    except (PoolInactive, ValueError, FileNotFoundError, OSError) as exc:
        print(f"[fail] {exc}", file=sys.stderr)
        return 1
    issues = verify(repo)
    if issues:
        for item in issues:
            print(f"[verify] {item}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
