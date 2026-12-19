"""调用日志只留 hash 与长度。"""
from __future__ import annotations

import hashlib
import json
from typing import Any


def payload_hash(text: str) -> tuple[str, int]:
    raw = text.encode("utf-8")
    return hashlib.sha256(raw).hexdigest(), len(raw)


def event(
    *,
    capability: str,
    provider: str,
    model: str,
    latency_ms: int,
    retries: int,
    degraded: bool,
    body: str,
    error_code: str | None = None,
) -> dict[str, Any]:
    digest, n = payload_hash(body)
    return {
        "capability": capability,
        "provider": provider,
        "model": model,
        "latency_ms": latency_ms,
        "retries": retries,
        "degraded": degraded,
        "payload_hash": digest,
        "payload_bytes": n,
        "error_code": error_code,
    }


def dumps_event(row: dict[str, Any]) -> str:
    return json.dumps(row, ensure_ascii=False, sort_keys=True)
