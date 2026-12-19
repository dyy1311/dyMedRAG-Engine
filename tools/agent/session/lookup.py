"""只读回看个人画像和召回桶。"""
from __future__ import annotations

from pathlib import Path
from typing import Any

from tools.agent.session.modes import _require_mode_tool
from tools.agent.session.review import PORTRAIT_FACT_GROUPS


def _personal_slot_names() -> tuple[str, ...]:
    return PORTRAIT_FACT_GROUPS + ("drug_mention",)


def read_portrait(
    session: dict[str, Any],
    *,
    repo: Path | None = None,
    answer_mode: str | None = None,
) -> list[dict[str, Any]]:
    """个人五组：槽名，以及 current 是否有正文。不交医学槽全文。"""
    if answer_mode is not None:
        _require_mode_tool(answer_mode, "read_portrait", repo=repo)
    allowed = set(_personal_slot_names())
    rows: list[dict[str, Any]] = []
    for dotted, slot in (session.get("slots") or {}).items():
        if dotted.partition(".")[0] not in allowed:
            continue
        text = str((slot.get("current") or {}).get("text") or "")
        rows.append({"slot": dotted, "nonempty": bool(text.strip()), "text": text})
    rows.sort(key=lambda item: item["slot"])
    return rows


def read_recall(
    session: dict[str, Any],
    *,
    repo: Path | None = None,
    answer_mode: str | None = None,
) -> list[dict[str, Any]]:
    """召回桶已有行。交给模型的是全文。年份空则留空。"""
    if answer_mode is not None:
        _require_mode_tool(answer_mode, "read_recall", repo=repo)
    rows: list[dict[str, Any]] = []
    for item in session.get("recall") or []:
        content = str(item.get("content") or "")
        rows.append({
            "book": str(item.get("book") or ""),
            "year": item.get("year") if item.get("year") not in (None, "") else "",
            "text_id": str(item.get("text_id") or ""),
            "lines": len(content.splitlines()) if content else 0,
            "content": content,
        })
    return rows
