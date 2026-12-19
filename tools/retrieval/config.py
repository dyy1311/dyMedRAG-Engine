"""读 rag_config 里 N4 需要的键。不进 recipe。"""
from __future__ import annotations

from pathlib import Path
from typing import Any

import yaml

ROOT = Path(__file__).resolve().parents[2]


def load_rag(repo: Path | None = None) -> dict[str, Any]:
    path = (repo or ROOT) / "rag_config.yaml"
    data = yaml.safe_load(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise ValueError("rag_config.yaml 不是映射")
    return data


def stopword_path(repo: Path, rag: dict) -> Path:
    rel = ((rag.get("index") or {}).get("sparse") or {}).get("stopword")
    if not rel:
        raise ValueError("rag_config.index.sparse.stopword 未登记")
    return repo / str(rel)


def terms_paths(repo: Path, rag: dict) -> list[Path] | None:
    if rag.get("collections", {}).get("l3", {}).get("status") == "reserved":
        return None
    rel = (rag.get("retrieval") or {}).get("terms")
    if not rel:
        raise ValueError("rag_config.retrieval.terms 未登记")
    items = rel if isinstance(rel, list) else [rel]
    paths = [repo / str(x) for x in items if str(x).strip()]
    if not paths:
        raise ValueError("rag_config.retrieval.terms 为空")
    return paths


def retrieval_params(rag: dict) -> tuple[int, int, int, int]:
    spec = rag.get("retrieval") or {}
    return (
        int(spec["candidate_k"]),
        int(spec["topk"]),
        int(spec["sparse_k"]),
        int(spec["min_should_match"]),
    )


def rerank_params(rag: dict) -> tuple[bool, int, int, str]:
    spec = (rag.get("retrieval") or {}).get("rerank")
    if not isinstance(spec, dict):
        raise ValueError("rag_config.retrieval.rerank 未登记")
    enabled = spec["enabled"]
    if enabled not in (True, False):
        raise ValueError("rag_config.retrieval.rerank.enabled 须是 true|false")
    keep = int(spec["keep"])
    max_doc_chars = int(spec["max_doc_chars"])
    instruct = str(spec["instruct"] or "").strip()
    if keep < 1:
        raise ValueError("rag_config.retrieval.rerank.keep 必须 >= 1")
    if max_doc_chars < 1:
        raise ValueError("rag_config.retrieval.rerank.max_doc_chars 必须 >= 1")
    if not instruct:
        raise ValueError("rag_config.retrieval.rerank.instruct 为空")
    return bool(enabled), keep, max_doc_chars, instruct


def rerank_workers(rag: dict) -> int:
    value = rag["retrieval"]["rerank"].get("workers", 1)
    if type(value) is not int or value < 1:
        raise ValueError("rag_config.retrieval.rerank.workers 必须是正整数")
    return value


def fusion_k(rag: dict) -> int:
    return int(((rag.get("index") or {}).get("fusion") or {})["k"])


def index_id(rag: dict) -> str:
    return str((rag.get("index") or {})["id"])


def license_policy(rag: dict) -> dict:
    return dict(rag.get("license_policy") or {})


def safety_section_types(rag: dict) -> list[str]:
    types = list(rag.get("safety_section_types") or [])
    if len(types) != 6:
        raise ValueError("rag_config.safety_section_types 必须是六段")
    return types
