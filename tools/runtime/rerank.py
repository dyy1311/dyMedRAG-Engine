"""云端文本精排：DashScope HTTP，不 import 厂商 SDK。"""
from __future__ import annotations

import json
import time
from pathlib import Path
from typing import Any, Callable

import requests

from tools.runtime.config import ProviderConfigError, resolve_rerank
from tools.runtime.events import event

ROOT = Path(__file__).resolve().parents[2]
ENDPOINT_PATH = "/services/rerank/text-rerank/text-rerank"


class RerankError(RuntimeError):
    """精排槽缺失或调用失败。"""


def _parse_results(payload: dict[str, Any], n_in: int) -> list[dict[str, Any]]:
    if payload.get("code"):
        raise RerankError(f"{payload.get('code')}: {payload.get('message')}")
    output = payload.get("output") or {}
    rows = output.get("results")
    if not isinstance(rows, list) or not rows:
        raise RerankError("精排返回空 results")
    out = []
    seen: set[int] = set()
    for row in rows:
        if not isinstance(row, dict):
            raise RerankError("精排 results 项须为对象")
        idx = int(row["index"])
        if idx < 0 or idx >= n_in:
            raise RerankError(f"精排 index={idx} 越界")
        if idx in seen:
            raise RerankError(f"精排 index={idx} 重复")
        seen.add(idx)
        out.append({"index": idx, "relevance_score": float(row["relevance_score"])})
    return out


def rerank_texts(
    query: str,
    documents: list[str],
    *,
    top_n: int,
    instruct: str,
    repo: Path | None = None,
    cancelled: Callable[[], bool] | None = None,
) -> list[dict[str, Any]]:
    """query + 文档列表 → [{index, relevance_score}]，按分数降序。"""
    if not str(query or "").strip():
        raise RerankError("query 为空")
    if not documents or any(not isinstance(d, str) or not d.strip() for d in documents):
        raise RerankError("documents 含空串")
    if top_n < 1:
        raise RerankError("top_n 必须 >= 1")
    instruct = str(instruct or "").strip()
    if not instruct:
        raise RerankError("instruct 为空")
    try:
        model, base_url, api_key, rt = resolve_rerank(repo=repo or ROOT)
    except ProviderConfigError as exc:
        raise RerankError(str(exc)) from exc
    contracts = rt.get("contracts") or {}
    timeout = int(contracts.get("timeout_sec") or 30)
    retries = int(contracts.get("max_retries") or 0)
    url = f"{base_url.rstrip('/')}{ENDPOINT_PATH}"
    body = {
        "model": model,
        "input": {"query": query, "documents": documents},
        "parameters": {
            "top_n": min(top_n, len(documents)),
            "return_documents": False,
            "instruct": instruct,
        },
    }
    headers = {
        "Authorization": f"Bearer {api_key}",
        "Content-Type": "application/json",
    }
    last: Exception | None = None
    started = time.monotonic()
    for attempt in range(retries + 1):
        if cancelled and cancelled():
            raise RerankError('精排已取消')
        try:
            resp = requests.post(url, headers=headers, json=body, timeout=timeout)
            if resp.status_code != 200:
                last = RerankError(f"HTTP {resp.status_code}: {resp.text[:200]}")
                continue
            results = _parse_results(resp.json(), len(documents))
            event(
                capability="rerank",
                provider="cloud",
                model=model,
                latency_ms=int((time.monotonic() - started) * 1000),
                retries=attempt,
                degraded=False,
                body=json.dumps({"n": len(documents), "top_n": top_n}, ensure_ascii=False),
            )
            return results
        except (requests.RequestException, OSError, KeyError, ValueError, TypeError) as exc:
            last = exc
    raise RerankError(f"精排调用失败：{last}")
