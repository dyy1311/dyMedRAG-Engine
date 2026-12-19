"""vector 切片运行范围：互斥 --all / --group / --new-only / --corpus。

--new-only = 用户所说 new_one：尚未在 vector/manifest.jsonl 登记的篇（增量）。
只读 chunk 总账与 corpus ingest；不改 corpus/、chunk/。
"""
from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[2]

MODES = ("all", "group", "new-only", "corpus")


class ScopeError(ValueError):
    """范围参数冲突或非法。"""


@dataclass
class VectorDoc:
    """一篇待切片输入（只读路径）。"""

    corpus_id: str
    layer: str
    group: str
    input_path: Path  # 相对仓库根的 ingest 文件
    blocks_path: Path  # 相对仓库根的 A11
    chunk_status: str | None = None
    blocked_reason: str | None = None
    input_sha256: str | None = None
    a11_sha256: str | None = None


@dataclass
class RunScope:
    mode: str
    requested: str | None
    to_process: list[VectorDoc] = field(default_factory=list)
    skipped: list[tuple[str, str]] = field(default_factory=list)

    @property
    def corpus_ids(self) -> list[str]:
        return [d.corpus_id for d in self.to_process]


def default_chunk_manifest(repo: Path | None = None) -> Path:
    return (repo or ROOT) / "chunk" / "manifest.jsonl"


def default_vector_manifest(repo: Path | None = None) -> Path:
    return (repo or ROOT) / "vector" / "manifest.jsonl"


def default_embed_manifest(repo: Path | None = None) -> Path:
    return (repo or ROOT) / "vector" / "embed_manifest.jsonl"


def default_index_manifest(repo: Path | None = None, index_id: str | None = None) -> Path:
    """vector/index/{id}/qdrant_manifest.jsonl。必须带 index_id。"""
    if not index_id:
        raise ScopeError("灌库账本路径需要 index_id")
    return (repo or ROOT) / "vector" / "index" / index_id / "qdrant_manifest.jsonl"


def registered_index_ids(index_manifest: Path) -> set[str]:
    """已在稠密灌库账本登记的 corpus_id。"""
    return {str(r["corpus_id"]) for r in read_jsonl(index_manifest) if r.get("corpus_id")}


def default_corpus_root(repo: Path | None = None) -> Path:
    return (repo or ROOT) / "corpus"


def default_chunk_root(repo: Path | None = None) -> Path:
    return (repo or ROOT) / "chunk"


def file_sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def read_jsonl(path: Path) -> list[dict]:
    if not path.is_file():
        return []
    rows = []
    for line in path.read_text(encoding="utf-8").splitlines():
        if line.strip():
            rows.append(json.loads(line))
    return rows


def registered_vector_ids(vector_manifest: Path) -> set[str]:
    """已在 vector 产物账本登记的 corpus_id。"""
    return {str(r["corpus_id"]) for r in read_jsonl(vector_manifest) if r.get("corpus_id")}


def registered_embed_ids(embed_manifest: Path) -> set[str]:
    """已在嵌入账本登记的 corpus_id。"""
    return {str(r["corpus_id"]) for r in read_jsonl(embed_manifest) if r.get("corpus_id")}


@dataclass
class EmbedDoc:
    """一篇待嵌入输入（只读已切片 text jsonl）。"""

    corpus_id: str
    layer: str
    group: str
    text_rel: str  # 相对 vector/，如 text/l1_anatomy/L1-A.jsonl


@dataclass
class IndexDoc:
    """一篇待灌入向量库（只读已嵌入 jsonl）。"""

    corpus_id: str
    layer: str
    group: str
    embed_rel: str  # 相对 vector/，如 embed/l1_anatomy/L1-A.jsonl
    n_vectors: int
    embedding_model: str
    dim: int
    text_rel: str = ""
    text_sha256: str = ""
    embed_sha256: str = ""


@dataclass
class EmbedScope:
    mode: str
    requested: str | None
    to_process: list[EmbedDoc] = field(default_factory=list)
    skipped: list[tuple[str, str]] = field(default_factory=list)

    @property
    def corpus_ids(self) -> list[str]:
        return [d.corpus_id for d in self.to_process]


def group_of_input(input_path: str) -> str:
    """ingest/l1_physiology/foo.md → l1_physiology。"""
    parts = Path(input_path).parts
    if len(parts) >= 2 and parts[0] == "ingest":
        return parts[1]
    return parts[0] if parts else ""


def resolve(
    *,
    all_docs: bool = False,
    group: str | None = None,
    new_only: bool = False,
    corpus: str | None = None,
    chunk_rows: list[dict] | None = None,
    vector_ids: set[str] | None = None,
    repo: Path | None = None,
) -> RunScope:
    """解析范围。多个互斥旗标同时给出 → ScopeError。"""
    chosen = [
        flag
        for flag, on in (
            ("all", all_docs),
            ("group", bool(group)),
            ("new-only", new_only),
            ("corpus", bool(corpus)),
        )
        if on
    ]
    if len(chosen) > 1:
        raise ScopeError(f"范围参数互斥，同时给出：{', '.join(chosen)}")
    if not chosen:
        raise ScopeError(
            "必须指定范围之一：--all / --group <group> / --new-only（new_one）/ --corpus <id>"
        )
    mode = chosen[0]
    requested = corpus or group or (None if mode == "all" else mode)
    repo = repo or ROOT
    chunk_root = default_chunk_root(repo)
    corpus_root = default_corpus_root(repo)
    rows = chunk_rows if chunk_rows is not None else read_jsonl(default_chunk_manifest(repo))
    done = vector_ids if vector_ids is not None else registered_vector_ids(
        default_vector_manifest(repo)
    )

    scope = RunScope(mode=mode, requested=requested)
    for row in rows:
        cid = str(row.get("corpus_id") or "")
        if not cid:
            continue
        input_rel = str(row.get("input_path") or "")
        blocks_rel = str(row.get("blocks_path") or "")
        layer = str(row.get("layer") or "")
        grp = group_of_input(input_rel)

        if mode == "corpus" and cid != corpus:
            continue
        if mode == "group" and grp != group:
            continue
        if mode == "new-only" and cid in done:
            scope.skipped.append((cid, "in_vector_manifest"))
            continue

        doc = VectorDoc(
            corpus_id=cid,
            layer=layer,
            group=grp,
            input_path=corpus_root / input_rel,
            blocks_path=chunk_root / blocks_rel,
            chunk_status=row.get("chunk_status"),
            blocked_reason=row.get("blocked_reason"),
            input_sha256=row.get("input_sha256"),
            a11_sha256=row.get("a11_sha256"),
        )
        scope.to_process.append(doc)
    return scope


def resolve_embed(
    *,
    all_docs: bool = False,
    group: str | None = None,
    new_only: bool = False,
    corpus: str | None = None,
    vector_rows: list[dict] | None = None,
    embed_ids: set[str] | None = None,
    repo: Path | None = None,
) -> EmbedScope:
    """嵌入范围。全集是已切片篇（vector/manifest.jsonl），不是 A13。"""
    chosen = [
        flag
        for flag, on in (
            ("all", all_docs),
            ("group", bool(group)),
            ("new-only", new_only),
            ("corpus", bool(corpus)),
        )
        if on
    ]
    if len(chosen) > 1:
        raise ScopeError(f"范围参数互斥，同时给出：{', '.join(chosen)}")
    if not chosen:
        raise ScopeError(
            "必须指定范围之一：--all / --group <group> / --new-only（new_one）/ --corpus <id>"
        )
    mode = chosen[0]
    requested = corpus or group or (None if mode == "all" else mode)
    repo = repo or ROOT
    rows = vector_rows if vector_rows is not None else read_jsonl(default_vector_manifest(repo))
    done = embed_ids if embed_ids is not None else registered_embed_ids(
        default_embed_manifest(repo)
    )
    scope = EmbedScope(mode=mode, requested=requested)
    for row in rows:
        cid = str(row.get("corpus_id") or "")
        if not cid:
            continue
        grp = str(row.get("group") or "")
        if mode == "corpus" and cid != corpus:
            continue
        if mode == "group" and grp != group:
            continue
        if mode == "new-only" and cid in done:
            scope.skipped.append((cid, "in_embed_manifest"))
            continue
        text_rel = str(row.get("text_path") or "")
        if not text_rel:
            raise ScopeError(f"{cid}: vector 账本缺 text_path")
        scope.to_process.append(
            EmbedDoc(
                corpus_id=cid,
                layer=str(row.get("layer") or ""),
                group=grp,
                text_rel=text_rel,
            )
        )
    return scope


@dataclass
class IndexScope:
    mode: str
    requested: str | None
    to_process: list[IndexDoc] = field(default_factory=list)
    skipped: list[tuple[str, str]] = field(default_factory=list)

    @property
    def corpus_ids(self) -> list[str]:
        return [d.corpus_id for d in self.to_process]


def resolve_index(
    *,
    all_docs: bool = False,
    group: str | None = None,
    new_only: bool = False,
    corpus: str | None = None,
    embed_rows: list[dict] | None = None,
    index_ids: set[str] | None = None,
    index_id: str | None = None,
    repo: Path | None = None,
) -> IndexScope:
    """灌库范围。全集是已嵌入篇（vector/embed_manifest.jsonl）。"""
    chosen = [
        flag
        for flag, on in (
            ("all", all_docs),
            ("group", bool(group)),
            ("new-only", new_only),
            ("corpus", bool(corpus)),
        )
        if on
    ]
    if len(chosen) > 1:
        raise ScopeError(f"范围参数互斥，同时给出：{', '.join(chosen)}")
    if not chosen:
        raise ScopeError(
            "必须指定范围之一：--all / --group <group> / --new-only（new_one）/ --corpus <id>"
        )
    mode = chosen[0]
    requested = corpus or group or (None if mode == "all" else mode)
    repo = repo or ROOT
    rows = embed_rows if embed_rows is not None else read_jsonl(default_embed_manifest(repo))
    done = index_ids if index_ids is not None else registered_index_ids(
        default_index_manifest(repo, index_id)
    )
    scope = IndexScope(mode=mode, requested=requested)
    for row in rows:
        cid = str(row.get("corpus_id") or "")
        if not cid:
            continue
        grp = str(row.get("group") or "")
        if mode == "corpus" and cid != corpus:
            continue
        if mode == "group" and grp != group:
            continue
        if mode == "new-only" and cid in done:
            scope.skipped.append((cid, "in_qdrant_manifest"))
            continue
        embed_rel = str(row.get("embed_path") or "")
        if not embed_rel:
            raise ScopeError(f"{cid}: embed 账本缺 embed_path")
        scope.to_process.append(
            IndexDoc(
                corpus_id=cid,
                layer=str(row.get("layer") or ""),
                group=grp,
                embed_rel=embed_rel,
                n_vectors=int(row.get("n_vectors") or 0),
                embedding_model=str(row.get("embedding_model") or ""),
                dim=int(row.get("dim") or 0),
                text_rel=str(row.get("text_path") or ""),
                text_sha256=str(row.get("text_sha256") or ""),
                embed_sha256=str(row.get("embed_sha256") or ""),
            )
        )
    return scope


def format_plan(scope: RunScope) -> str:
    lines = [
        f"[plan] mode={scope.mode} requested={scope.requested} "
        f"to_process={len(scope.to_process)} to_skip={len(scope.skipped)}"
    ]
    for doc in scope.to_process:
        lines.append(f"  process  {doc.corpus_id}  group={doc.group} layer={doc.layer}")
    for cid, why in scope.skipped:
        lines.append(f"  skip     {cid}  reason={why}")
    return "\n".join(lines)


def scope_to_dict(scope: RunScope) -> dict[str, Any]:
    return {
        "mode": scope.mode,
        "requested": scope.requested,
        "to_process": scope.corpus_ids,
        "skipped": [{"corpus_id": c, "reason": r} for c, r in scope.skipped],
    }
