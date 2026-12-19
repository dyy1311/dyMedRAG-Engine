"""N4 之后按 collection 精排。不改 MATCH/RRF，跨表不互相打分。"""
from __future__ import annotations

from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Event, Lock
from typing import Any

from tools.retrieval.timing import measure
from tools.retrieval.config import load_rag, rerank_params, rerank_workers
from tools.runtime.cancel import current_cancel
from tools.runtime.rerank import RerankError, rerank_texts

ScoreFn = Callable[[str, list[str], int, str], list[dict[str, Any]]]


def _doc_text(hit: dict[str, Any], max_chars: int) -> str:
    """只送正文。text_id 留在命中上对回，不进 API 文档串。"""
    if "text" not in hit:
        raise RerankError(f"精排缺正文 text_id={hit.get('text_id')}")
    raw = str(hit.get("text") or "").strip()
    if not raw:
        raise RerankError(f"精排缺正文 text_id={hit.get('text_id')}")
    if len(raw) <= max_chars:
        return raw
    return raw[:max_chars]


@measure("apply_rerank")
def apply_rerank(
    groups: dict[str, list[dict[str, Any]]],
    query: str,
    *,
    enabled: bool,
    keep: int,
    max_doc_chars: int,
    instruct: str,
    score_fn: ScoreFn | None = None,
    workers: int = 1,
) -> dict[str, list[dict[str, Any]]]:
    """每表独立精排后截 keep。enabled=false 原样返回，不写 rerank 字段。

    query 必须是用户原问。N2 扩词只给 MATCH/嵌入，禁止把 aligned 送进来。
    """
    if not enabled:
        return groups
    if keep < 1:
        raise RerankError("keep 必须 >= 1")
    if max_doc_chars < 1:
        raise RerankError("max_doc_chars 必须 >= 1")
    if type(workers) is not int or workers < 1:
        raise RerankError("workers 必须是正整数")
    slot = current_cancel()  # 取消开关绑定在发起线程，工作线程不能自行查找。
    failed = Event()
    lock = Lock()
    failures: list[Exception] = []

    def cancelled():
        return failed.is_set() or (slot is not None and slot.cancelled)

    def rank(name):
        rows = groups[name]
        if not rows:
            return []
        docs = [_doc_text(row, max_doc_chars) for row in rows]
        top_n = min(keep, len(rows))
        if score_fn is None:
            ranked = rerank_texts(query, docs, top_n=top_n, instruct=instruct, cancelled=cancelled)
        else:
            ranked = score_fn(query, docs, top_n, instruct)
        if cancelled():
            raise RerankError("精排已取消")
        if not ranked:
            raise RerankError(f"{name} 精排无结果")
        hits = []
        for item in ranked[:keep]:
            idx = int(item["index"])
            hit = dict(rows[idx])
            hit["rerank"] = float(item["relevance_score"])
            hits.append(hit)
        return hits

    def run(name):
        if failed.is_set():
            return []
        try:
            if cancelled():
                raise RerankError("精排已取消")
            return rank(name)
        except Exception as exc:
            # 先保存实际故障，避免其他表的退出信号按输入顺序遮住它。
            with lock:
                if not failures:
                    failures.append(exc)
                    failed.set()
            return []

    if workers == 1 or len(groups) < 2:
        out = {name: run(name) for name in groups}
    else:
        with ThreadPoolExecutor(max_workers=min(workers, len(groups))) as pool:
            out = dict(zip(groups, pool.map(run, groups), strict=True))
    if failures:
        raise failures[0]
    return out


def rerank_joined(
    groups: dict[str, list[dict[str, Any]]],
    query: str,
    *,
    repo: Path | None = None,
    enabled: bool | None = None,
    score_fn: ScoreFn | None = None,
) -> dict[str, list[dict[str, Any]]]:
    """读 rag_config.retrieval.rerank；enabled 显式覆盖 yaml。"""
    rag = load_rag(repo)
    on, keep, max_doc_chars, instruct = rerank_params(rag)
    if enabled is not None:
        on = enabled
    return apply_rerank(
        groups,
        query,
        enabled=on,
        keep=keep,
        max_doc_chars=max_doc_chars,
        instruct=instruct,
        score_fn=score_fn,
        workers=rerank_workers(rag),
    )
