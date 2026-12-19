"""用户页阶段事件。没有监听者时什么都不做，不改变会话结果。"""
from __future__ import annotations

from contextvars import ContextVar, Token
from typing import Any, Callable

ProgressFn = Callable[[dict[str, Any]], None]
_sink: ContextVar[ProgressFn | None] = ContextVar("user_progress_sink", default=None)


def bind_progress(fn: ProgressFn) -> Token:
    """这一问的阶段交给调用方。用完必须 reset。"""
    return _sink.set(fn)


def reset_progress(token: Token) -> None:
    _sink.reset(token)


def stage(name: str, state: str, count: int | None = None, text: str | None = None) -> None:
    """发出一个阶段。count 只在召回结束时带上。text 只在开场带上这一句原话。"""
    fn = _sink.get()
    if fn is None:
        return
    event: dict[str, Any] = {"type": "stage", "stage": name, "state": state}
    if count is not None:
        event["count"] = count
    if text:
        event["text"] = text
    fn(event)


def fill_rows(filled: list[str], snapshot: dict[str, Any]) -> list[dict[str, Any]]:
    """compact 追踪的一行槽：槽名、正文、证据 id。没有正文也保留。"""
    rows: list[dict[str, Any]] = []
    for dotted in filled:
        group, _, key = str(dotted).partition(".")
        slot = (snapshot.get(group) or {}).get(key) or {}
        if not isinstance(slot, dict):
            slot = {}
        text = str(slot.get("text") or "").strip()
        evidence = [str(item) for item in (slot.get("evidence_ids") or []) if str(item).strip()]
        rows.append({"name": str(dotted), "text": text, "evidence": evidence})
    return rows


def note_fills(rows: list[dict[str, Any]]) -> None:
    """把刚写入的槽送给用户页。没有监听者时什么都不做。"""
    if not rows:
        return
    fn = _sink.get()
    if fn is None:
        return
    fn({"type": "fills", "items": rows})


def note_archive(text: str, *, done: bool = False) -> None:
    """变更链整理提示。句子由宿主抽定，页面原样显示，这一轮不再换。"""
    fn = _sink.get()
    if fn is None:
        return
    event: dict[str, Any] = {"type": "archive", "state": "done" if done else "start"}
    if text:
        event["text"] = text
    fn(event)


def note_cache(text: str) -> None:
    """cache_query 记下的原句。像素诊室交给病史汇报医师说。"""
    fn = _sink.get()
    if fn is None or not text:
        return
    fn({"type": "cache", "text": text})


def answer_delta(text: str) -> None:
    """把给用户的出口通过的全文送出去。不送思维过程和工具原文。"""
    fn = _sink.get()
    if fn is None or not text:
        return
    fn({"type": "delta", "text": text, "approved": True})
