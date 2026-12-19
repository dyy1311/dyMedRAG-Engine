"""面向用户的会话视图。只含通过出口的回答；普通受众不带画像明细。"""
from __future__ import annotations

from typing import Any

from tools.agent.clock import strip_stamp
from tools.agent.session.ledger import visible_message
from tools.agent.session.review import PORTRAIT_FACT_GROUPS

_PERSONAL = set(PORTRAIT_FACT_GROUPS + ("drug_mention",))
_MEDICAL = {"mechanism", "diagnosis", "clinical", "summary"}
# 依据摘要里的步骤名上限，以及回答依据正文截断长度。改了就改变这条视图的含义，留在代码里。
_STEP_CAP = 20
_RECALL_CHARS = 200


def recall_count_of(session: dict[str, Any], dialog_id: int, *, pending_ids=()) -> int:
    """这一句 chain_log 里 kind=recall 的 text_id 去重数。"""
    seen: set[str] = set(pending_ids)
    for event in session.get("chain_log") or []:
        if event.get("kind") != "recall" or int(event.get("dialog_id") or 0) != int(dialog_id):
            continue
        text_id = str((event.get("body") or {}).get("text_id") or "")
        if text_id:
            seen.add(text_id)
    return len(seen)


def _changed_slots(session: dict[str, Any], dialog_id: int) -> list[dict[str, str]]:
    """本轮戳上、正文非空、且和 last 不同的九组槽。last 为空也算变化。"""
    rows: list[dict[str, str]] = []
    for dotted, slot in (session.get("slots") or {}).items():
        if not isinstance(slot, dict):
            continue
        group = str(dotted).partition(".")[0]
        if group in _PERSONAL:
            kind = "personal"
        elif group in _MEDICAL:
            kind = "medical"
        else:
            continue
        current = slot.get("current") or {}
        stamp = current.get("session_dialog_id") or {}
        if int(stamp.get("dialog_id") or 0) != int(dialog_id):
            continue
        text = str(current.get("text") or "")
        if not text.strip():
            continue
        last_text = str((slot.get("last") or {}).get("text") or "")
        if last_text == text:
            continue
        rows.append({"name": str(dotted), "kind": kind, "text": text})
    rows.sort(key=lambda item: item["name"])
    return rows


def _excerpt(text: str) -> str:
    """正文收成一行，最多 200 字。"""
    flat = " ".join(str(text or "").split())
    return flat[:_RECALL_CHARS]


def _text_name(row: dict[str, Any], book: str) -> str:
    """文本名：挂链末节标题，否则书名。"""
    hang = row.get("hang") if isinstance(row.get("hang"), dict) else {}
    chain = hang.get("chain") if isinstance(hang.get("chain"), list) else []
    if chain and isinstance(chain[-1], dict):
        title = str(chain[-1].get("unit_title") or "").strip()
        if title:
            return title
    for key in ("title", "work_title", "chunk_title", "book"):
        value = str(row.get(key) or "").strip()
        if value:
            return value
    return book.strip()


def _recall_index(session: dict[str, Any]) -> dict[str, dict[str, Any]]:
    """按 text_id 找到桶里的正文和标题。"""
    found: dict[str, dict[str, Any]] = {}
    for row in session.get("recall") or []:
        if not isinstance(row, dict):
            continue
        text_id = str(row.get("text_id") or "").strip()
        if text_id:
            found.setdefault(text_id, dict(row))
    for key in ("opening_recall", "appended_recall"):
        bucket = session.get(key) or {}
        if not isinstance(bucket, dict):
            continue
        for book, rows in bucket.items():
            for rec in rows or []:
                if not isinstance(rec, dict):
                    continue
                text_id = str(rec.get("text_id") or "").strip()
                if not text_id:
                    continue
                current = found.setdefault(text_id, {"book": str(book)})
                if not str(current.get("content") or "").strip() and rec.get("content"):
                    current["content"] = rec.get("content")
                if not current.get("hang") and rec.get("hang"):
                    current["hang"] = rec.get("hang")
                if not str(current.get("book") or "").strip():
                    current["book"] = str(book)
    return found


def _recall_cites(session: dict[str, Any], dialog_id: int, indexed=None) -> list[dict[str, str]]:
    """这一句入桶的召回，按 text_id 去重。文本名加正文前 200 字。"""
    if indexed is None:
        indexed = _recall_index(session)
    rows: list[dict[str, str]] = []
    seen: set[str] = set()
    for event in session.get("chain_log") or []:
        if event.get("kind") != "recall" or int(event.get("dialog_id") or 0) != int(dialog_id):
            continue
        body = event.get("body") or {}
        text_id = str(body.get("text_id") or "").strip()
        if not text_id or text_id in seen:
            continue
        seen.add(text_id)
        source = indexed.get(text_id) or {}
        book = str(source.get("book") or body.get("book") or "").strip()
        rows.append({
            "name": _text_name(source, book),
            "text_id": text_id,
            "excerpt": _excerpt(str(source.get("content") or "")),
        })
    return rows


def _thought_steps(session: dict[str, Any], dialog_id: int) -> list[str]:
    """画像链和分析链的步骤名，按发生顺序去重，空名跳过。"""
    steps: list[str] = []
    seen: set[str] = set()
    for event in session.get("chain_log") or []:
        if event.get("kind") != "trace" or int(event.get("dialog_id") or 0) != int(dialog_id):
            continue
        name = str((event.get("body") or {}).get("name") or "").strip()
        if not name or name in seen:
            continue
        seen.add(name)
        steps.append(name)
        if len(steps) >= _STEP_CAP:
            break
    return steps


def _slot_fills(session: dict[str, Any], dialog_id: int) -> list[dict[str, Any]]:
    """思考链写入的槽，顺序与 compact 追踪一致。证据是 id，不是召回正文。"""
    rows: list[dict[str, Any]] = []
    for event in session.get("chain_log") or []:
        if event.get("kind") != "fill" or int(event.get("dialog_id") or 0) != int(dialog_id):
            continue
        body = event.get("body") or {}
        name = str(body.get("name") or "").strip()
        if not name:
            continue
        evidence = [item for item in str(body.get("result") or "").split() if item]
        rows.append({"name": name, "text": str(body.get("written") or "").strip(), "evidence": evidence})
    return rows


def answer_trace(session: dict[str, Any], dialog_id: int, audience: str, *, recall_index=None) -> dict[str, Any]:
    """一问的依据摘要。普通受众只留计数。"""
    slots = _changed_slots(session, dialog_id)
    public = audience != "professional"
    return {
        "portrait_updated": len(slots),
        "recall_count": recall_count_of(session, dialog_id),
        "portrait_slots": [] if public else slots,
        "thought_steps": [] if public else _thought_steps(session, dialog_id),
        "recalls": [] if public else _recall_cites(session, dialog_id, recall_index),
        "fills": [] if public else _slot_fills(session, dialog_id),
    }


def user_dialogs(session: dict[str, Any], audience: str) -> list[dict[str, Any]]:
    """一句要有原文，并且已经有通过出口的全文，才出现在对话里。"""
    rows: list[dict[str, Any]] = []
    ledger: dict[int, list] = {}
    chain: dict[int, list] = {}
    for event in session.get("ledger") or []:
        ledger.setdefault(int(event["dialog_id"]), []).append(event)
    for event in session.get("chain_log") or []:
        chain.setdefault(int(event.get("dialog_id") or 0), []).append(event)
    index = _recall_index(session) if audience == "professional" else None
    for dialog_id, events in ledger.items():
        # 只给投影函数本轮的两段流水，避免逐轮重扫全量日志。
        turn = {"slots": session.get("slots"), "ledger": events, "chain_log": chain.get(dialog_id, [])}
        query = ""
        for item in events:
            if item.get("type") == "user_query":
                query = strip_stamp(str((item.get("body") or {}).get("text") or "")).strip()
        answer = visible_message(turn, dialog_id).strip()
        if query and answer:
            rows.append({
                "dialog_id": int(dialog_id),
                "user_query": query,
                "ai_answer": answer,
                "trace": answer_trace(turn, dialog_id, audience, recall_index=index),
            })
    return rows


def user_portraits(session: dict[str, Any], audience: str) -> list[dict[str, str]]:
    """专业用户看当前态里有正文的槽。普通受众得到空列表。"""
    if audience != "professional":
        return []
    rows: list[dict[str, str]] = []
    for dotted, slot in (session.get("slots") or {}).items():
        if not isinstance(slot, dict):
            continue
        group = str(dotted).partition(".")[0]
        if group in _PERSONAL:
            kind = "personal"
        elif group in _MEDICAL:
            kind = "medical"
        else:
            continue
        text = str((slot.get("current") or {}).get("text") or "")
        if not text.strip():
            continue
        rows.append({"name": str(dotted), "kind": kind, "text": text})
    rows.sort(key=lambda item: item["name"])
    return rows
