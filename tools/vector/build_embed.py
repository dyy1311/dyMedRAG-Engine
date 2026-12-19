#!/usr/bin/env python3
"""build_embed — 对已切片 text_chunk 调 B1 嵌入并落盘。

范围互斥（必选其一）；全集是 vector/manifest.jsonl（已切片篇），不是 A13：
  --all              全部已切片篇
  --group <group>    按 ingest 组
  --new-only         增量（new_one）：尚未在 vector/embed_manifest.jsonl 登记的篇
  --corpus <id>      单篇（corpus_id）

默认 dry-run（只数块，不调 API）；--apply 才写 vector/embed/。
不改 corpus/、chunk/、切片 jsonl。不写向量库（B2 未冻）。
"""
from __future__ import annotations

import argparse
import json
import sys
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from tools.vector.build_chunks import upsert_manifest, validate_chunks  # noqa: E402
from tools.vector.embed import embed_texts, make_vector_id, _slot  # noqa: E402
from tools.vector.scope import (  # noqa: E402
    ScopeError,
    default_embed_manifest,
    file_sha256,
    format_plan,
    resolve_embed,
)
from tools.vector.structure import retrieval_text  # noqa: E402

_PROJECT = (
    "record_type",
    "layer",
    "collection",
    "subject",
    "source_type",
    "reference_role",
    "license",
    "license_status",
    "year",
    "system_ids",
    "topic_ids",
)


def _slot_meta(slot: str = "embedding", *, repo: Path) -> dict:
    conf = _slot(slot, repo=repo)
    return {"model": conf["model"], "dim": conf["dim"]}


def artifact_relpath(group: str, corpus_id: str) -> str:
    """相对 vector/：embed/<组>/{corpus_id}.jsonl。"""
    if not group or group in (".", "..") or "/" in group or "\\" in group:
        raise ValueError(f"非法 group: {group!r}")
    if not corpus_id:
        raise ValueError("corpus_id 为空")
    return f"embed/{group}/{corpus_id}.jsonl"


def load_chunks(path: Path) -> list[dict]:
    if not path.is_file():
        raise FileNotFoundError(f"切片 text 不存在: {path}")
    rows = []
    for line in path.read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        row = json.loads(line)
        if row.get("record_type") == "text_chunk":
            rows.append(row)
    validate_chunks(rows)
    return rows


def point_from_chunk(chunk: dict, vec: list[float], *, model: str, dim: int) -> dict:
    """向量点：投影字段 + embedding。不含正文。"""
    text_id = str(chunk.get("text_id") or "")
    if not text_id:
        raise ValueError("chunk 缺 text_id")
    if len(vec) != dim:
        raise ValueError(f"维数 {len(vec)} ≠ {dim}")
    point = {
        "record_type": "text_chunk",
        "text_id": text_id,
        "vector_id": make_vector_id(text_id, model),
        "embedding_model": model,
        "dim": dim,
        "embedding": vec,
    }
    for key in _PROJECT:
        if key in chunk and key != "record_type":
            point[key] = chunk[key]
    return point


def embed_one(
    chunks: list[dict],
    *,
    model: str,
    dim: int,
    embed_fn,
) -> list[dict]:
    """对一篇的 text_chunk 出向量点。embed_fn 可注入。"""
    texts = []
    for i, chunk in enumerate(chunks):
        text = retrieval_text(chunk)
        if not text:
            raise ValueError(f"第 {i} 块检索文本为空")
        texts.append(text)
    vecs = embed_fn(texts)
    if len(vecs) != len(chunks):
        raise ValueError(f"返回条数 {len(vecs)} ≠ 输入 {len(chunks)}")
    return [
        point_from_chunk(chunk, vec, model=model, dim=dim)
        for chunk, vec in zip(chunks, vecs)
    ]


def write_points(doc, points: list[dict], vector_root: Path, *, model: str, dim: int) -> dict:
    rel = artifact_relpath(doc.group, doc.corpus_id)
    path = vector_root / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8") as fh:
        for row in points:
            fh.write(json.dumps(row, ensure_ascii=False) + "\n")
    return {
        "corpus_id": doc.corpus_id,
        "layer": doc.layer,
        "group": doc.group,
        "embed_path": rel,
        "embed_sha256": file_sha256(path),
        "text_path": doc.text_rel,
        "n_vectors": len(points),
        "embedding_model": model,
        "dim": dim,
        "updated_at": datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds"),
    }


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        description=(
            "B1 批量嵌入。范围互斥："
            "--all / --group / --new-only(new_one) / --corpus（corpus_id）。"
            "默认 dry-run（不调 API）；--apply 写 vector/embed/。"
        )
    )
    scope = p.add_mutually_exclusive_group(required=True)
    scope.add_argument("--all", action="store_true", help="全部已切片篇")
    scope.add_argument(
        "--group",
        metavar="GROUP",
        help="按 ingest 组，如 l1_anatomy、l5_literature",
    )
    scope.add_argument(
        "--new-only",
        action="store_true",
        help="增量（new_one）：尚未在 vector/embed_manifest.jsonl 登记的篇",
    )
    scope.add_argument("--corpus", metavar="ID", help="单篇 corpus_id")
    mode = p.add_mutually_exclusive_group()
    mode.add_argument("--dry-run", action="store_true", help="只出计划（默认，不调 API）")
    mode.add_argument("--apply", action="store_true", help="调用嵌入 API 并写盘")
    p.add_argument("--slot", default="embedding", help="runtime 能力槽，默认 embedding")
    p.add_argument(
        "--workers",
        type=int,
        default=1,
        help="并发线程数（默认 1=串行；多篇=文档级，单篇=HTTP 批级；两层不叠）",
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
    repo = args.repo or ROOT
    try:
        scope = resolve_embed(
            all_docs=args.all,
            group=args.group,
            new_only=args.new_only,
            corpus=args.corpus,
            repo=repo,
        )
    except ScopeError as exc:
        print(f"[usage] {exc}", file=sys.stderr)
        return 2

    print(format_plan(scope))
    apply = bool(args.apply)
    workers = max(1, args.workers)
    vector_root = repo / "vector"
    manifest_path = default_embed_manifest(repo)
    docs = list(scope.to_process)
    # 多篇走文档级，单篇走 HTTP 批级；进入文档级后批级降 1，避免两层嵌套放大 QPS
    if len(docs) > 1:
        doc_workers, batch_workers = workers, 1
    else:
        doc_workers, batch_workers = 1, workers

    def work(doc):
        try:
            path = vector_root / doc.text_rel
            text_sha = file_sha256(path) if apply else None
            chunks = load_chunks(path)
            n = len(chunks)
            if not apply:
                return ("dry", doc.corpus_id, None, n, None)
            meta = _slot_meta(args.slot, repo=repo)
            points = embed_one(
                chunks,
                model=meta["model"],
                dim=meta["dim"],
                embed_fn=lambda texts, s=args.slot, w=batch_workers: embed_texts(
                    texts, slot=s, workers=w, repo=repo
                ),
            )
            if file_sha256(path) != text_sha:
                raise ValueError("嵌入期间切片发生变化，请重新运行 build_embed")
            row = write_points(
                doc, points, vector_root, model=meta["model"], dim=meta["dim"]
            )
            row["text_sha256"] = text_sha
            return ("ok", doc.corpus_id, row, n, None)
        except Exception as exc:  # noqa: BLE001 — CLI 汇总报错
            return ("fail", doc.corpus_id, None, 0, str(exc))

    if doc_workers > 1 and len(docs) > 1:
        with ThreadPoolExecutor(max_workers=min(doc_workers, len(docs))) as pool:
            produced = list(pool.map(work, docs))
    else:
        produced = [work(doc) for doc in docs]

    ok = 0
    fail = 0
    for status, cid, row, n, err in produced:
        if status == "fail":
            print(f"  fail     {cid}  {err}", file=sys.stderr)
            fail += 1
            continue
        if status == "ok":
            upsert_manifest(manifest_path, row)
            print(f"  wrote    {cid}  vectors={row['n_vectors']}")
        else:
            print(f"  dry-run  {cid}  chunks={n}")
        ok += 1
    print(f"[{'apply' if apply else 'dry-run'}] ok={ok} fail={fail}")
    return 1 if fail else 0


if __name__ == "__main__":
    sys.exit(main())
