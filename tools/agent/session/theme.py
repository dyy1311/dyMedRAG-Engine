"""一份会话上的画像三态、召回桶和戳。没有主题层。"""
from __future__ import annotations

import copy
import uuid
from typing import Any

from tools.agent.session.kit import empty_portrait


def dialog_stamp(session_id: str, dialog_id: int) -> dict[str, Any]:
    return {
        "session_id": session_id,
        "dialog_id": int(dialog_id),
    }


def empty_state() -> dict[str, Any]:
    return {
        "session_dialog_id": dialog_stamp("", 0),
        "text": "",
        "evidence_ids": [],
    }


def _dotted_slots(portrait: dict[str, Any]) -> list[str]:
    names: list[str] = []
    for group, slots in portrait.items():
        if group == "gaps" or not isinstance(slots, dict):
            continue
        for key in slots:
            names.append(f"{group}.{key}")
    return names


def _blank_slots(portrait: dict[str, Any]) -> dict[str, Any]:
    slots: dict[str, Any] = {}
    for dotted in _dotted_slots(portrait):
        slots[dotted] = {
            "previous": {},
            "last": empty_state(),
            "current": empty_state(),
        }
    return slots


def new_session(
    session_id: str | None = None,
    *,
    repo=None,
    user_id: str | None = None,
    data_root=None,
) -> dict[str, Any]:
    """空会话：一份三态、一个召回桶、一个 hint 池、一个会话窗口。"""
    sid = session_id or uuid.uuid4().hex[:12]
    blank = empty_portrait(repo=repo)
    session = {
        "session_id": sid,
        "user_id": str(user_id or ""),
        "data_root": str(data_root) if data_root else "",
        "next_dialog": 1,
        "next_seq": 1,
        "next_chain_seq": 1,
        "queries": [],
        "pending_replies": [],
        "slots": _blank_slots(blank),
        "recall": [],
        "opening_recall": {},
        "appended_recall": {},
        "hint_collections": [],
        "archive_change_idle": 0,
        "ledger": [],
        "chain_log": [],
        "dialog_summary": {"text": "", "through_dialog_id": 0},
    }
    from tools.agent.session.files import ensure_session_files

    ensure_session_files(session)
    return session


def push_dialog(state: dict[str, Any], text: str) -> int:
    """会话内 dialog 递增。"""
    dialog_id = int(state["next_dialog"])
    state["next_dialog"] = dialog_id + 1
    state["queries"].append(
        {
            "dialog_id": dialog_id,
            "text": str(text or ""),
        }
    )
    return dialog_id


def write_state(
    page: dict[str, Any],
    dotted: str,
    *,
    text: str,
    evidence_ids: list[Any],
    stamp: dict[str, Any],
) -> None:
    """写 current，盖本条 dialog 戳。"""
    page["slots"][dotted]["current"] = {
        "session_dialog_id": dict(stamp),
        "text": text,
        "evidence_ids": list(evidence_ids),
    }


def copy_last_into_current(page: dict[str, Any], dotted: str, stamp: dict[str, Any] | None = None) -> None:
    """没重写的槽：正文和证据编号抄上一轮。传入 stamp 时采用戳换成这一次。"""
    last = copy.deepcopy(page["slots"][dotted]["last"])
    if stamp is not None:
        last["session_dialog_id"] = copy.deepcopy(stamp)
    page["slots"][dotted]["current"] = last


def snapshot_theme(page: dict[str, Any]) -> dict[str, Any]:
    """走链前的槽位三态、召回桶和 hint 池。失败时整份恢复。"""
    return {
        "slots": copy.deepcopy(page.get("slots") or {}),
        "recall": copy.deepcopy(page.get("recall") or []),
        "hint_collections": list(page.get("hint_collections") or []),
        "opening_recall": copy.deepcopy(page.get("opening_recall") or {}),
        "appended_recall": copy.deepcopy(page.get("appended_recall") or {}),
    }


def restore_theme(page: dict[str, Any], snap: dict[str, Any]) -> None:
    page["slots"] = copy.deepcopy(snap["slots"])
    page["recall"] = copy.deepcopy(snap["recall"])
    page["hint_collections"] = list(snap.get("hint_collections") or [])
    page["opening_recall"] = copy.deepcopy(snap.get("opening_recall") or {})
    page["appended_recall"] = copy.deepcopy(snap.get("appended_recall") or {})


def rotate_theme(page: dict[str, Any], groups: tuple[str, ...] | None = None) -> None:
    """last 有正文则按原戳归档进 previous，再 last ← current，current 清空。groups 为空则全部槽。"""
    allowed = None if groups is None else set(groups)
    for dotted, slot in page["slots"].items():
        group = dotted.partition(".")[0]
        if allowed is not None and group not in allowed:
            continue
        last = slot.get("last") or empty_state()
        if str(last.get("text") or "").strip():
            stamp = last.get("session_dialog_id") or {}
            slot["previous"][int(stamp.get("dialog_id") or 0)] = copy.deepcopy(last)
        slot["last"] = copy.deepcopy(slot["current"])
        slot["current"] = empty_state()


def seed_current(page: dict[str, Any], portrait: dict[str, Any], stamp: dict[str, Any]) -> None:
    """把一份平文画像写入 current。"""
    for dotted in list(page["slots"]):
        group, _, key = dotted.partition(".")
        val = ((portrait or {}).get(group) or {}).get(key)
        if isinstance(val, dict):
            text = str(val.get("text") or "")
            ids = list(val.get("evidence_ids") or [])
        else:
            text, ids = "", []
        if not text.strip():
            continue
        write_state(page, dotted, text=text, evidence_ids=ids, stamp=stamp)


def flat_portrait(page: dict[str, Any], which: str) -> dict[str, Any]:
    """把某一态收成思考链平文。空正文的槽为 None。"""
    out: dict[str, Any] = {}
    for dotted, slot in page["slots"].items():
        group, _, key = dotted.partition(".")
        state = slot.get(which) or empty_state()
        text = str(state.get("text") or "")
        block = out.setdefault(group, {})
        if text.strip():
            block[key] = {
                "text": text,
                "evidence_ids": list(state.get("evidence_ids") or []),
            }
        else:
            block[key] = None
    return out


def new_recall_records(page, opening, appended):
    """待入桶的唯一记录。预览计数与成功后的提交共用去重规则。"""
    seen = {str(row.get("text_id") or "") for row in page["recall"]}
    seen.discard("")
    for source in (opening or {}, appended or {}):
        for book, rows in source.items():
            for rec in rows or []:
                text_id = str(rec.get("text_id") or "")
                if not text_id or text_id in seen:
                    continue
                seen.add(text_id)
                yield book, text_id, rec


def seal_recall(
    page: dict[str, Any],
    opening: dict[str, list[dict[str, Any]]] | None,
    appended: dict[str, list[dict[str, Any]]] | None,
    stamp: dict[str, Any],
) -> list[dict[str, Any]]:
    """把开场和追加里还没有的 text_id 收进召回桶。返回新入桶的行。"""
    added: list[dict[str, Any]] = []
    for book, text_id, rec in new_recall_records(page, opening, appended):
        row = {
            "session_dialog_id": dict(stamp),
            "book": str(book),
            "text_id": text_id,
            "content": str(rec.get("content") or ""),
        }
        if rec.get("year") not in (None, ""):
            row["year"] = rec.get("year")
        page["recall"].append(row)
        added.append(row)
    return added


def opening_with_bucket(
    page: dict[str, Any],
    fresh: dict[str, list[dict[str, Any]]] | None,
) -> dict[str, list[dict[str, Any]]]:
    """同书同号优先送本轮完整命中。未命中的首存行只供回顾。"""
    seen = {str(row.get("text_id") or "") for row in page["recall"]}
    current = {}
    for book, rows in (fresh or {}).items():
        for rec in rows or []:
            text_id = str(rec.get("text_id") or "")
            if text_id and text_id in seen:
                current.setdefault((str(book), text_id), rec)
    opening: dict[str, list[dict[str, Any]]] = {}
    for row in page["recall"]:
        book = str(row.get("book") or "bucket")
        hit = current.get((book, str(row["text_id"])))
        if hit is not None:
            opening.setdefault(book, []).append(dict(hit))
            continue
        record = {
            "text_id": row["text_id"],
            "content": row.get("content") or "",
            "hang": {"chain": []},
            "history_only": True,
        }
        if book.startswith("L2-SPL-") and type(row.get("year")) is int:
            record["year"] = row["year"]
        opening.setdefault(book, []).append(record)
    for book, rows in (fresh or {}).items():
        for rec in rows or []:
            text_id = str(rec.get("text_id") or "")
            if not text_id or text_id in seen:
                continue
            seen.add(text_id)
            opening.setdefault(str(book), []).append(dict(rec))
    return opening
