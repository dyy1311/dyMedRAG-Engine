"""A10 继承投影：切片时从 A2/A3 原样复制，collection 按 registry 取值。

规则（字段契约）：跨层只 copy，不 re-derive。
- 身份/执照/标题/路径：只读 A2
- year / year_status：A2 有该键用 A2（含 JSON null）；否则用 A3
- L5/L6 额外字段只读 A2（citations → citation）
- license_status 不按 license 派生
- 语义标签（system_* / topic_*）本轮不写
"""
from __future__ import annotations

import json
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

import yaml

from tools.chunk.scope import layer_manifest_files

_ROOT = Path(__file__).resolve().parents[2]

# A2 缺则失败的身份键（不从 A3 补、不派生）
_A2_REQUIRED = (
    "corpus_id",
    "layer",
    "source_type",
    "reference_role",
    "license",
    "license_status",
    "title",
)

# 仅当 A2 带该键时写入 payload（层附加，不补 null）
_A2_OPTIONAL = (
    "set_id",
    "primary_disease",
    "hit_tier",
    "updated_at",
)

_DEFERRED = frozenset(
    {
        "vector_id",
        "system_ids",
        "system_labels",
        "topic_ids",
        "topic_labels",
        "entity_type",
        "entity_keys",
        "entity_ids",
        "disease_mentions",
    }
)

_KEY_ORDER = [
    "record_type",
    "layer",
    "collection",
    "subject",
    "source_type",
    "reference_role",
    "license",
    "license_status",
    "year",
    "year_status",
    "edition",
    "work_title",
    "source_path",
    "url",
    "corpus_id",
    "text_id",
    "unit_id",
    "parent_unit_id",
    "ancestor_unit_ids",
    "chunk_index",
    "line_start",
    "line_end",
    "content_hash",
    "chunk_title",
    "chapter",
    "section",
    "content_type",
    "unit_level",
    "unit_level_name",
    "unit_title",
    "unit_path",
    "unit_title_path",
    "child_unit_ids",
    "member_text_ids",
    "unit_abstract",
    "abstract_source",
    "set_id",
    "primary_disease",
    "hit_tier",
    "citation",
    "updated_at",
    "text",
]


class PayloadError(ValueError):
    """继承投影失败：缺 A2/A3、缺必填、或 collection 无法展开。"""


@lru_cache(maxsize=1)
def load_rag_config() -> dict:
    data = yaml.safe_load((_ROOT / "rag_config.yaml").read_text(encoding="utf-8"))
    if not isinstance(data, dict) or "payload_profiles" not in data:
        raise PayloadError("rag_config.yaml 缺 payload_profiles")
    if "collections" not in data:
        raise PayloadError("rag_config.yaml 缺 collections")
    return data


def collection_name(
    layer: str,
    *,
    subject: str,
    primary_disease: str | None,
    collections: dict,
) -> str:
    """按 registry 取物理 collection 名。L1 用 subject；L5/L6 用 primary_disease 展开 pattern。"""
    if layer == "L1":
        hits = [c for c in collections["l1"] if c["subject"] == subject]
        if len(hits) != 1:
            raise PayloadError(
                f"L1 subject={subject!r} 在 collections.l1 中命中 {len(hits)} 条"
            )
        return hits[0]["name"]
    key = layer.lower()
    if key not in collections:
        raise PayloadError(f"rag_config.collections 无 {key}")
    rec = collections[key]
    if "name" in rec:
        return rec["name"]
    if "pattern" in rec:
        if not primary_disease:
            raise PayloadError(f"{layer} 缺 primary_disease，无法展开 collection")
        return rec["pattern"].format(disease=primary_disease)
    raise PayloadError(f"collections.{key} 无 name 或 pattern")


def inherit_from_rows(a2: dict, a3: dict, rag: dict) -> dict:
    """从一行 A2 + 一行 A3 抽出 payload 继承字段。"""
    cid = a2.get("corpus_id") or "?"
    missing_a2 = [k for k in _A2_REQUIRED if k not in a2]
    if missing_a2:
        raise PayloadError(f"{cid}: A2 缺 {missing_a2}")

    source_path = (a2.get("files") or {}).get("ingest") or a2.get("path")
    if not source_path:
        raise PayloadError(f"{cid}: A2 无 files.ingest 也无 path")

    out = {k: a2[k] for k in _A2_REQUIRED if k != "title"}
    out["work_title"] = a2["title"]
    out["source_path"] = source_path
    out["edition"] = a2["edition"] if "edition" in a2 else None
    out["url"] = a2["url"] if "url" in a2 else None
    # L1/L4 写 subject；L5/L6 A2 无该键，疾病键在 primary_disease，原样用作 subject
    if "subject" in a2 and a2["subject"] not in (None, ""):
        out["subject"] = a2["subject"]
    elif a2.get("primary_disease") not in (None, ""):
        out["subject"] = a2["primary_disease"]
    else:
        raise PayloadError(f"{cid}: A2 无 subject 也无 primary_disease")

    # year / year_status：键在哪份制品就从哪份取，不编造
    for key in ("year", "year_status"):
        if key in a2:
            out[key] = a2[key]
        elif key in a3:
            out[key] = a3[key]
        else:
            out[key] = None

    for key in _A2_OPTIONAL:
        if key in a2:
            out[key] = a2[key]
    if "citations" in a2:
        out["citation"] = a2["citations"]
    elif "citation" in a2:
        out["citation"] = a2["citation"]

    disease = out.get("primary_disease")
    out["collection"] = collection_name(
        out["layer"],
        subject=out["subject"],
        primary_disease=str(disease) if disease else None,
        collections=rag["collections"],
    )
    _assert_inherit_required(out, rag)
    return out


def attach(record: dict, inherit: dict) -> dict:
    """把继承字段并到切片行。切片字段覆盖同名键；缺必填失败。"""
    rec_cid = record.get("corpus_id")
    inherit_cid = inherit["corpus_id"]
    if rec_cid and rec_cid != inherit_cid:
        raise PayloadError(f"corpus_id 不一致: 切片 {rec_cid} vs A2 {inherit_cid}")
    merged = {**inherit, **record}
    for key in _DEFERRED:
        merged.pop(key, None)
    ordered = _order_keys(merged)
    _assert_record_required(ordered)
    return ordered


@dataclass
class PayloadIndex:
    """A2/A3 按 corpus_id 索引。load 一次，逐篇 for_corpus。"""

    a2: dict
    a3: dict
    rag: dict

    @classmethod
    def load(cls, repo: Path) -> PayloadIndex:
        corpus = Path(repo) / "corpus"
        ingest = corpus / "ingest"
        a2 = _index_jsonl(layer_manifest_files(ingest), label="A2")
        a3_path = corpus / "lifecycle_index.jsonl"
        if not a3_path.is_file():
            raise PayloadError(f"A3 不存在: {a3_path}")
        a3 = _index_jsonl([a3_path], label="A3")
        return cls(a2=a2, a3=a3, rag=load_rag_config())

    def for_corpus(self, corpus_id: str) -> dict:
        if corpus_id not in self.a2:
            raise PayloadError(f"A2 无此 corpus_id: {corpus_id}")
        if corpus_id not in self.a3:
            raise PayloadError(f"A3 无此 corpus_id: {corpus_id}")
        return inherit_from_rows(self.a2[corpus_id], self.a3[corpus_id], self.rag)


def _index_jsonl(paths: list[Path], *, label: str) -> dict:
    rows: dict[str, dict] = {}
    for path in paths:
        if not path.is_file():
            continue
        for line in path.read_text(encoding="utf-8").splitlines():
            if not line.strip():
                continue
            row = json.loads(line)
            cid = row.get("corpus_id")
            if not cid:
                raise PayloadError(f"{label} {path} 有行缺 corpus_id")
            if cid in rows:
                raise PayloadError(f"{label} 重复 corpus_id: {cid}")
            rows[cid] = row
    return rows


def _order_keys(row: dict) -> dict:
    ordered = {}
    for key in _KEY_ORDER:
        if key in row:
            ordered[key] = row[key]
    for key, value in row.items():
        if key not in ordered:
            ordered[key] = value
    return ordered


# 身份键禁止空串；unit_title 根节点允许 ""（structure 对 document 就是这样写的）
_NONEMPTY = frozenset(
    {
        "record_type",
        "layer",
        "collection",
        "subject",
        "source_type",
        "reference_role",
        "license",
        "license_status",
        "year_status",
        "work_title",
        "source_path",
        "corpus_id",
        "text_id",
        "content_hash",
        "unit_id",
        "abstract_source",
    }
)


def _missing_required(row: dict, keys: list[str], nullable: set[str]) -> list[str]:
    missing = []
    for key in keys:
        if key not in row:
            missing.append(key)
            continue
        value = row[key]
        if key not in nullable and value is None:
            missing.append(key)
            continue
        if key in _NONEMPTY and value == "":
            missing.append(key)
    return missing


def _required_keys(record_type: str, layer: str, rag: dict) -> tuple[list[str], set[str]]:
    spec = rag["payload_profiles"][record_type]
    required = list(spec["required"])
    required.extend(spec.get("layer_required", {}).get(layer, []))
    nullable = set(spec.get("nullable", []))
    return required, nullable


def _assert_inherit_required(inherit: dict, rag: dict) -> None:
    """继承 dict 尚无 record_type；先核共用必填（除切片键）。"""
    skip = {
        "record_type",
        "text_id",
        "content_hash",
        "unit_id",
        "ancestor_unit_ids",
        "unit_level",
        "unit_level_name",
        "child_unit_ids",
        "member_text_ids",
        "unit_path",
        "unit_title",
        "abstract_source",
    }
    layer = inherit["layer"]
    needed = set()
    for rec_type in ("text_chunk", "knowledge_unit"):
        keys, nullable = _required_keys(rec_type, layer, rag)
        needed.update(k for k in keys if k not in skip and k not in nullable)
    missing = _missing_required(inherit, sorted(needed), set())
    if missing:
        raise PayloadError(f"{inherit.get('corpus_id')}: payload 缺必填 {missing}")


def _assert_record_required(row: dict) -> None:
    rag = load_rag_config()
    rec_type = row.get("record_type")
    if rec_type not in rag["payload_profiles"]:
        raise PayloadError(f"未知 record_type: {rec_type!r}")
    keys, nullable = _required_keys(rec_type, row["layer"], rag)
    missing = _missing_required(row, keys, nullable)
    if missing:
        raise PayloadError(f"{row.get('corpus_id')}: {rec_type} 缺必填 {missing}")
