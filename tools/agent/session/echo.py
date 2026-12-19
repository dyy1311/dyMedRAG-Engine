"""内存 echo 三态。本阶段不落 SQLite。"""
from __future__ import annotations

from typing import Any

from tools.agent.session.kit import portrait_facts
from tools.agent.session.review import PORTRAIT_FACT_GROUPS, drug_caption


def pack_round(
    *,
    round_id: int,
    query: str,
    portrait: dict[str, Any],
    patient: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """一块 {round_id, query, drug, 四组}。drug 短句来自药名集合。"""
    if int(round_id) < 1:
        raise ValueError("round_id 从 1 起")
    return {
        "round_id": int(round_id),
        "query": str(query or ""),
        "drug": drug_caption(patient or {}, portrait or {}),
        "portrait": portrait_facts(portrait),
    }


def empty_current(*, round_id: int = 0) -> dict[str, Any]:
    """本轮尚未写入时的空块。"""
    return {
        "round_id": int(round_id),
        "query": "",
        "drug": "",
        "portrait": {name: {} for name in PORTRAIT_FACT_GROUPS},
    }


def next_round_id(previous_echo: list[dict[str, Any]] | None) -> int:
    """本问题下一轮戳。列表空则从 1 起。"""
    previous = list(previous_echo or [])
    if not previous:
        return 1
    return max(int(row["round_id"]) for row in previous) + 1


def commit_round(
    *,
    previous_echo: list[dict[str, Any]] | None,
    current: dict[str, Any],
) -> tuple[list[dict[str, Any]], dict[str, Any], dict[str, Any]]:
    """答完：current 追加进 previous，last 滑到该块，本轮清空。"""
    previous = list(previous_echo or [])
    previous.append(dict(current))
    last = dict(current)
    return previous, last, empty_current()


def last_from_previous(previous_echo: list[dict[str, Any]] | None) -> dict[str, Any] | None:
    """last 是列表末条视图。空列表则没有上一轮。"""
    previous = list(previous_echo or [])
    if not previous:
        return None
    return dict(previous[-1])


def prior_query_of(last_block: dict[str, Any] | None) -> str:
    """子图 prior_query 只放最近一句。"""
    if not last_block:
        return ""
    return str(last_block.get("query") or "")


def reset_echo() -> tuple[list[dict[str, Any]], None, dict[str, Any]]:
    """turn_class=new：既往清空。"""
    return [], None, empty_current()
