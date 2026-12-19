"""上下文总表：按发生顺序追加，已写下的笔不覆盖。"""
from __future__ import annotations

import copy
import re
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterator

from tools.agent.clock import prefix_stamp, strip_stamp
from tools.agent.session.errors import SessionError
from tools.agent.session.files import append_jsonl, session_dir, write_page

HOST = "host"
_STATES = frozenset({"ok", "failed"})
# 关键词按这些分隔切开。这是匹配规则本身，不进配置。
_WORD_GAP = re.compile(r"[\s,，、;；]+")


def bind_user(session: dict[str, Any], user_id: str | None, *, data_root: Path | None = None) -> None:
    """选中虚拟档案后补上 user_id。已有用户不再改。"""
    if session.get("user_id") or not user_id:
        return
    session["user_id"] = str(user_id)
    if data_root is not None:
        session["data_root"] = str(data_root)
    from tools.agent.session.files import ensure_session_files

    ensure_session_files(session)


def events_of(session: dict[str, Any], dialog_id: int | None = None) -> list[dict[str, Any]]:
    rows = list(session.get("ledger") or [])
    if dialog_id is None:
        return rows
    return [item for item in rows if int(item["dialog_id"]) == int(dialog_id)]


def dialog_ids(session: dict[str, Any]) -> list[int]:
    return list(dict.fromkeys(int(row["dialog_id"]) for row in session.get("ledger") or []))


def append_event(
    session: dict[str, Any],
    *,
    dialog_id: int,
    type: str,
    model: str,
    body: dict[str, Any],
) -> dict[str, Any]:
    """追加一笔并同步写入 ledger.jsonl。有正文的笔，第一行是本机时区的时间。"""
    stored = dict(body)
    for key in ("text", "message"):
        value = stored.get(key)
        if isinstance(value, str) and value:
            stored[key] = prefix_stamp(value)
    return _append_prepared(session, dialog_id, type, model, stored)


def _append_prepared(
    session: dict[str, Any], dialog_id: int, event_type: str, model: str, stored: dict[str, Any],
) -> dict[str, Any]:
    """正文时间已由调用方生成，写入时不再改动。"""
    seq = int(session.get("next_seq") or 1)
    session["next_seq"] = seq + 1
    event = {
        "seq": seq,
        "dialog_id": int(dialog_id),
        "type": event_type,
        "model": model,
        "body": stored,
    }
    session.setdefault("ledger", []).append(event)
    append_jsonl(session, "ledger.jsonl", event)
    return event


def append_user_query(session: dict[str, Any], dialog_id: int, text: str) -> dict[str, Any]:
    return append_event(
        session, dialog_id=dialog_id, type="user_query", model=HOST, body={"text": str(text or "")},
    )


def append_tool_call(
    session: dict[str, Any],
    dialog_id: int,
    tool: str,
    args: dict[str, Any] | None = None,
    *,
    model: str = "llm_session_main",
) -> dict[str, Any]:
    return append_event(
        session,
        dialog_id=dialog_id,
        type="tools_call",
        model=model,
        body={"tool": tool, "args": dict(args or {})},
    )


def append_feedback(
    session: dict[str, Any],
    dialog_id: int,
    tool: str,
    state: str,
    message: str,
    *,
    model: str,
) -> dict[str, Any]:
    return append_stamped_feedback(session, dialog_id, tool, state, prefix_stamp(str(message or "")), model=model)


def append_stamped_feedback(
    session: dict[str, Any],
    dialog_id: int,
    tool: str,
    state: str,
    message: str,
    *,
    model: str,
) -> dict[str, Any]:
    """保存与当轮材料相同的带时间反馈，空正文保持为空。"""
    if state not in _STATES:
        raise SessionError(f"tool_feedback.state 必须是 ok|failed，得到 {state}")
    body = {"tool": tool, "state": state, "message": message}
    return _append_prepared(session, dialog_id, "tool_feedback", model, body)


def append_answer(
    session: dict[str, Any],
    dialog_id: int,
    text: str,
    *,
    model: str = "llm_session_main",
) -> dict[str, Any]:
    return append_event(
        session, dialog_id=dialog_id, type="ai_answer", model=model, body={"text": str(text or "")},
    )


def _last_approved_exit(events: list[dict[str, Any]]) -> dict[str, Any] | None:
    for item in reversed(events):
        body = item.get("body") or {}
        if item.get("type") == "tool_feedback" and body.get("tool") == "exit" and body.get("state") == "ok":
            return item
    return None


def visible_dialog(session: dict[str, Any], dialog_id: int) -> list[dict[str, Any]]:
    """只取用户原话和最后一次通过出口的回答，保留原始事件时间和对话号。"""
    events = events_of(session, dialog_id)
    rows = [item for item in events if item.get("type") == "user_query"]
    answer = _last_approved_exit(events)
    if answer is not None:
        rows.append(answer)
    return rows


def visible_message(session: dict[str, Any], dialog_id: int) -> str:
    """页面去掉总账第一行时间，保留急症首行和完整回答。"""
    answer = _last_approved_exit(events_of(session, dialog_id))
    return strip_stamp(str(answer["body"].get("message") or "")) if answer else ""


def last_feedback(session: dict[str, Any], dialog_id: int, tool: str) -> str:
    message = ""
    for item in events_of(session, dialog_id):
        body = item.get("body") or {}
        if item.get("type") == "tool_feedback" and body.get("tool") == tool:
            message = str(body.get("message") or "")
    return message


def ensure_user_event(session: dict[str, Any], dialog_id: int, text: str) -> None:
    if any(item.get("type") == "user_query" for item in events_of(session, dialog_id)):
        return
    append_user_query(session, dialog_id, text)


def write_chain_log(
    session: dict[str, Any],
    dialog_id: int,
    tool: str,
    result: str,
    written: str,
    *,
    action: str = "",
    name: str = "",
    step_id: str = "",
    error: str = "",
    kind: str = "trace",
) -> None:
    """追加一条 chain_log。主 agent 不能选这个工具。"""
    seq = int(session.get("next_chain_seq") or 1)
    session["next_chain_seq"] = seq + 1
    event = {
        "seq": seq,
        "dialog_id": int(dialog_id),
        "kind": kind,
        "body": {
            "tool": str(tool or ""),
            "result": str(result or ""),
            "written": str(written or ""),
            "action": str(action or written or ""),
            "name": str(name or tool or ""),
            "step_id": str(step_id or ""),
            "error": str(error or ""),
        },
    }
    session.setdefault("chain_log", []).append(event)
    append_jsonl(session, "chain_log.jsonl", event)


def log_chain_turns(session: dict[str, Any], dialog_id: int, turns: list[dict[str, Any]] | None) -> None:
    """按思考链已经返回的 turn 顺序追加 trace。"""
    for turn in turns or []:
        if not isinstance(turn, dict):
            continue
        write_chain_log(
            session,
            dialog_id,
            str(turn.get("name") or turn.get("action") or ""),
            str(turn.get("error") or ""),
            str(turn.get("action") or ""),
            action=str(turn.get("action") or ""),
            name=str(turn.get("name") or ""),
            step_id=str(turn.get("step_id") or ""),
            error=str(turn.get("error") or ""),
            kind="trace",
        )
        for item in turn.get("fills") or []:
            if not isinstance(item, dict):
                continue
            name = str(item.get("name") or "").strip()
            if not name:
                continue
            evidence = [str(one) for one in (item.get("evidence") or []) if str(one).strip()]
            write_chain_log(
                session,
                dialog_id,
                "",
                " ".join(evidence),
                str(item.get("text") or ""),
                action="patch",
                name=name,
                step_id=str(turn.get("step_id") or ""),
                kind="fill",
            )


def append_recall(session: dict[str, Any], dialog_id: int, row: dict[str, Any]) -> None:
    """入桶的新行记入 chain_log，不把正文写进总表。"""
    content = str(row.get("content") or "")
    body: dict[str, Any] = {
        "book": str(row.get("book") or ""),
        "text_id": str(row.get("text_id") or ""),
        "lines": len(content.splitlines()) if content else 0,
    }
    if row.get("year") not in (None, ""):
        body["year"] = row.get("year")
    seq = int(session.get("next_chain_seq") or 1)
    session["next_chain_seq"] = seq + 1
    event = {"seq": seq, "dialog_id": int(dialog_id), "kind": "recall", "body": body}
    session.setdefault("chain_log", []).append(event)
    append_jsonl(session, "chain_log.jsonl", event)


def _keyword_list(raw: str) -> list[str]:
    """空白、逗号或顿号分开的词。空串表示不做关键词过滤。"""
    return [item for item in _WORD_GAP.split(str(raw or "").strip()) if item]


def _event_sentence(item: dict[str, Any]) -> dict[str, str] | None:
    """一笔里能读的句子。工具调用参数不是句子。时间戳行不参与匹配，也不交回。"""
    kind = str(item.get("type") or "")
    body = item.get("body") or {}
    if kind in {"user_query", "ai_answer"}:
        text = strip_stamp(str(body.get("text") or ""))
    elif kind == "tool_feedback":
        text = strip_stamp(str(body.get("message") or ""))
    else:
        return None
    if not text:
        return None
    sentence = {"type": kind, "text": text}
    if kind == "tool_feedback":
        sentence["tool"] = str(body.get("tool") or "")
    return sentence


def _dialogs_hitting(rows: list[dict[str, Any]], words: list[str]) -> list[dict[str, Any]]:
    """任一词出现在某句正文里，就收下该 dialog_id 的全部句子。"""
    folded = [word.casefold() for word in words]
    grouped: dict[int, list[dict[str, str]]] = {}
    hits: list[int] = []
    for item in rows:
        dialog_id = int(item["dialog_id"])
        grouped.setdefault(dialog_id, [])
        sentence = _event_sentence(item)
        if sentence is None:
            continue
        grouped[dialog_id].append(sentence)
        if dialog_id not in hits and any(word in sentence["text"].casefold() for word in folded):
            hits.append(dialog_id)
    return [{"dialog_id": dialog_id, "sentences": grouped[dialog_id]} for dialog_id in hits]


def business_ledger(session: dict[str, Any], dialog_id: int | None = None) -> list[dict[str, Any]]:
    """模型回看和监测共用。按获准的动作构造状态，禁止转发内部工具正文。"""
    from tools.agent.change_chain.host import confirm_payload
    from tools.agent.session.context_cfg import MODE_TOOLS

    events = events_of(session, dialog_id)
    pending = confirm_payload(session)["dialog_id"]
    approved = {}
    for item in events:
        body = item["body"]
        if item["type"] == "tool_feedback" and body.get("tool") == "exit" and body.get("state") == "ok":
            approved[item["dialog_id"]] = item

    rows = []
    for item in events:
        number = item["dialog_id"]
        if item["type"] == "user_query" or item is approved.get(number):
            rows.append(copy.deepcopy(item))
            continue
        body = item["body"]
        if item["type"] != "tool_feedback" or body.get("state") != "ok":
            continue
        tool = body.get("tool")
        if tool == "archive_proposal":
            label = "已生成提案，待确认" if number == pending else "曾生成提案，提交状态以实际写入记录为准"
        elif tool == "archive_cancel" and item["model"] == HOST:
            label = "已取消剩余提案"
        elif tool == "archive_write" and item["model"] == HOST:
            label = "已提交勾选条目"
        elif tool in MODE_TOOLS and tool != "archive_write":
            label = "已完成"
        else:
            continue
        rows.append({**item, "body": {"tool": tool, "state": "ok", "message": label}})
    return rows


def read_ledger(
    session: dict[str, Any],
    dialog_id: int | None = None,
    *,
    keywords: str = "",
    repo: Path | None = None,
    answer_mode: str | None = None,
) -> list[dict[str, Any]]:
    """模型必须指定回答模式。无模式的内部调用保留原始账本核对能力。"""
    from tools.agent.session.modes import _require_mode_tool

    if answer_mode is not None:
        _require_mode_tool(answer_mode, "read_ledger", repo=repo)
        source = business_ledger(session, dialog_id)
    else:
        source = events_of(session, dialog_id)
    if dialog_id is not None and not source:
        raise SessionError(f"本会话没有 dialog_id={int(dialog_id)}")
    words = _keyword_list(keywords)
    if not words:
        return source if answer_mode is not None else copy.deepcopy(source)
    return _dialogs_hitting(source, words)


def record_lookup(
    session: dict[str, Any],
    dialog_id: int,
    tool: str,
    full_text: str,
    *,
    repo: Path | None = None,
    args: dict[str, Any] | None = None,
) -> None:
    """翻页工具：模型看到全文，总表 tool_feedback 按首尾截断。"""
    message = _clip_feedback(full_text, repo=repo)
    with rollback_failed_append(session):
        append_tool_call(session, dialog_id, tool, args)
        append_feedback(session, dialog_id, tool, "ok", message, model="host")


def _clip_feedback(text: str, *, repo: Path | None) -> str:
    from tools.agent.session.context_cfg import load_context_config

    cfg = load_context_config(repo=repo)
    head = int(cfg["tool_feedback_head"])
    tail = int(cfg["tool_feedback_tail"])
    raw = str(text or "")
    if len(raw) <= head + tail:
        return raw
    return raw[:head] + "\n…\n" + raw[-tail:]


def note_route(session: dict[str, Any], dialog_id: int, intent: str, tools: list[str]) -> None:
    """记下主 agent 对这一句的意图和选中的工具。只给调试台看。"""
    session.setdefault("routes", []).append({
        "dialog_id": int(dialog_id),
        "intent": intent,
        "tools": list(tools),
    })


def touch_page(session: dict[str, Any]) -> None:
    write_page(session)


def _state_at(slot: dict[str, Any], dialog_id: int) -> dict[str, Any]:
    """当时画像：戳等于该句则取 current 或 last，否则取 previous。"""
    for name in ("current", "last"):
        state = slot.get(name) or {}
        stamp = state.get("session_dialog_id") or {}
        if int(stamp.get("dialog_id") or 0) == int(dialog_id) and str(state.get("text") or "").strip():
            return state
    previous = slot.get("previous") or {}
    found = previous.get(int(dialog_id))
    if found is None:
        found = previous.get(str(dialog_id))
    if isinstance(found, dict):
        return found
    return {"text": "", "evidence_ids": [], "session_dialog_id": {}}


def trace_dialog(session: dict[str, Any], dialog_id: int) -> dict[str, Any]:
    """取出一句的总表、过程、当时画像、入桶召回和固定槽快照。"""
    portrait = {
        dotted: _state_at(slot, dialog_id)
        for dotted, slot in (session.get("slots") or {}).items()
        if isinstance(slot, dict)
    }
    recalls = [
        row for row in (session.get("recall") or [])
        if int((row.get("session_dialog_id") or {}).get("dialog_id") or 0) == int(dialog_id)
    ]
    return {
        "ledger": events_of(session, dialog_id),
        "chain_log": [
            item for item in (session.get("chain_log") or [])
            if int(item.get("dialog_id") or 0) == int(dialog_id)
        ],
        "portrait": portrait,
        "recall": recalls,
        "patient_snapshot": session.get("patient_snapshot"),
    }


def reject_fixed_slot(session: dict[str, Any], dialog_id: int, tool: str) -> None:
    """旧固定槽接口只校验工具名。已知工具仍拒绝，不改档案或总账。"""
    if tool not in {"create", "read", "update"}:
        raise SessionError(f"未知固定槽工具 {tool}")


@contextmanager
def rollback_failed_append(session: dict[str, Any]) -> Iterator[None]:
    """同一会话由宿主串行写入。文件或索引报错时只撤回本次追加。"""
    folder = session_dir(session)
    path = folder / "ledger.jsonl" if folder else None
    rows = session.setdefault("ledger", [])
    count = len(rows)
    seq = int(session.get("next_seq") or 1)
    size = path.stat().st_size if path else 0
    try:
        yield
    except Exception:
        del rows[count:]
        session["next_seq"] = seq
        if path and path.stat().st_size > size:
            with path.open("r+b") as stream:
                stream.truncate(size)
        raise
