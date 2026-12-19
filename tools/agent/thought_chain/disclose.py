"""思考链全量披露：个体槽 + 开场/追加召回块 + 画像。不倒查、不编造正文。"""
from __future__ import annotations

from typing import Any


def build_disclose(
    *,
    query: str,
    intent: str,
    chain_id: str,
    patient: dict[str, Any] | None,
    descriptors: str,
    snapshot: dict[str, Any] | None,
    opening_recall: dict[str, list[dict[str, Any]]] | None = None,
    appended_recall: dict[str, list[dict[str, Any]]] | None = None,
    turn_opening: dict[str, list[dict[str, Any]]] | None = None,
) -> dict[str, Any]:
    """把模型每轮看到的召回块原样打出。"""
    snap = snapshot or {}
    portrait = {k: v for k, v in snap.items() if k != "gaps"}
    return {
        "query": query,
        "intent": intent,
        "chain_id": chain_id,
        "patient": patient or {},
        "descriptors": descriptors or "",
        "opening_recall": opening_recall or {},
        "turn_opening": turn_opening or {},
        "appended_recall": appended_recall or {},
        "portrait": portrait,
    }
