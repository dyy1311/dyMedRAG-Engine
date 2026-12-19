"""变更链的宿主侧：计数、账本、确认区。不把实现放进会话循环。"""
from __future__ import annotations

import json
from collections import Counter, deque
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Callable, Iterator
from uuid import uuid4

from tools.runtime.llm import RunCancelled
from tools.agent.session import diagnostics

from tools.agent.change_chain.run import run_archive_change, run_model_archive_change
from tools.agent.health.archive import ArchiveError, _classify_label, audience_for, open_archive, write_archive_fields
from tools.agent.health.archive_commit import ArchiveCommittedError

# 与 web/src/user/copy.ts 的 archiveOrganizing 同一套句子。抽中后这一轮不换。
ORGANIZING = {
    "zh": (
        "正在整理近期对话的用户画像。",
        "正在核对本轮画像和健康档案。",
        "正在整理可以写入档案的条目。",
    ),
    "en": (
        "Organizing the portrait from this conversation.",
        "Checking the portrait against the health archive.",
        "Preparing archive entries from this conversation.",
    ),
}

_AREAS: dict[tuple[str, str], dict[str, Any]] = {}
_STATUSES = ("none", "empty", "proposed", "failed")

# 主输入框里这几种说法是明确先不改。点名了确认区标签的句子留下确认区。
_DEFER_PHRASES = {
    "zh": ("先不改", "先别改", "暂不改", "先不修改", "先别修改", "先不写入", "先跳过"),
    "en": ("don't change", "do not change", "leave the archive", "skip the archive"),
}


def organizing_line(lang: str, dialog_id: int) -> str:
    """按这一句的 dialog_id 固定抽一句。同一句再取还是这一句。"""
    rows = ORGANIZING.get(lang) or ORGANIZING["zh"]
    return rows[int(dialog_id) % len(rows)]


def temp_choose_note(lang: str) -> str:
    """选工具时告诉主 agent：临时档案还没切回。"""
    if lang == "en":
        return (
            "A temporary profile was used and has not been switched back. "
            "Choose model_archive_change only when the user explicitly asks to update their own archive."
        )
    return "当前用过临时档案，还没有切回固定档案。只有用户明确要改自己的档案时才选 model_archive_change。"


def finish_pending_write(session: dict[str, Any]) -> None:
    """下一轮覆盖确认区或拍快照前，只补记已经提交的条目。"""
    from tools.agent.session.errors import SessionError

    area = _AREAS.get(_key(session))
    try:
        if area and area.get("committed"):
            _finish_confirm(session, area)
        elif session.get("user_id"):
            _note_write(session)
    except ArchiveError as exc:
        if area and area.get("committed"):
            raise SessionError("上一轮档案已写入，请先补记反馈再发送") from exc
        raise SessionError("上一轮档案补记未完成，请核对变更记录，恢复本机存储后再发送") from exc


def begin_turn(session: dict[str, Any], query: str, answer_lang: str) -> None:
    """主输入框的一句。档案密文不动。

    确认区还在时，只有这句明确先不改，或没有点名那些条目，才清掉确认区。
    点名了某条标签的句子留下确认区，再按这句正常问答。
    """
    session["archive_status"] = "none"
    area = _AREAS.get(_key(session))
    if area is not None and not _dismiss_confirm(query, area["items"], answer_lang):
        return
    drop_confirm(session)


def note_temp_request(session: dict[str, Any]) -> None:
    """这一问带着临时档案。真正跑过 execute 才算用过。"""
    session["temp_pending"] = True


def mark_temp_used(session: dict[str, Any]) -> None:
    """execute 已经拿着临时档案跑过。"""
    if session.get("temp_pending"):
        session["temp_archive_active"] = True


def release_temp(session: dict[str, Any]) -> None:
    """切回固定档案。计数从 0 重新计。"""
    session["temp_archive_active"] = False
    session["temp_pending"] = False
    session["archive_change_idle"] = 0
    from tools.agent.session.files import write_page

    write_page(session)


def _pending_items(area):
    # 写入已成功而反馈待补时，取消不能被解释成撤销已提交项。
    written = {item["label"] for item in area.get("committed", ())}
    return [item for item in area["items"] if item["label"] not in written]


def drop_confirm(session: dict[str, Any], *, state="discarded") -> None:
    area = _AREAS.pop(_key(session), None)
    if area:
        pending = _pending_items(area)
        diagnostics.proposal_event(area, state, pending, items=pending)


def cancel_confirm(session: dict[str, Any]) -> None:
    """丢掉确认区。不写档案，不另起一句。"""
    from tools.agent.session.ledger import append_feedback, events_of

    area = _AREAS.get(_key(session))
    if area is None:
        raise ArchiveError("没有待确认的条目")
    if area.get("committed"):
        # 先补齐已写档的事实。失败时保留原确认区，不能把已提交项记作取消。
        _finish_confirm(session, area)
        if _key(session) not in _AREAS:
            diagnostics.proposal_event(area, "cancelled", [], items=[])
            session["archive_status"] = "none"
            return
        area = _AREAS[_key(session)]
    dialog_id = int(area["dialog_id"])
    # 兼容仅存在于内存的确认区，禁止生成没有原提案的孤立取消记录。
    if any(row["type"] == "tool_feedback" and row["body"].get("tool") == "archive_proposal"
           and row["body"].get("state") == "ok" for row in events_of(session, dialog_id)):
        try:
            with _confirm_event(session, error="取消未完成，请重新取消"):
                append_feedback(session, dialog_id, "archive_cancel", "ok", "", model="host")
        except ArchiveError:
            diagnostics.proposal_event(area, "cancel_failed", _pending_items(area))
            raise
    drop_confirm(session, state="cancelled")
    session["archive_status"] = "none"


def drop_confirm_for(user_id: str, session_id: str) -> None:
    """关掉这一场会话时丢掉确认区。只从内存弹出，不写档案文件。"""
    _AREAS.pop((str(user_id), str(session_id)), None)


def confirm_payload(session: dict[str, Any], *, user_view: bool = False) -> dict[str, Any]:
    area = _AREAS.get(_key(session))
    if not area:
        return {"dialog_id": 0, "items": []}
    payload = {"dialog_id": int(area["dialog_id"]), "items": list(area["items"])}
    if user_view:
        payload["operation_id"] = area["operation_id"]
    if user_view and area.get("committed"):
        payload["committed_labels"] = list(dict.fromkeys(item["label"] for item in area["committed"]))
    return payload


def temporary_selected(session: dict[str, Any]) -> bool:
    """选择临时档案后，首次执行前也不能把它当作固定档案。"""
    return bool(session.get("temp_pending") or session.get("temp_archive_active"))


def archive_reply_note(session: dict[str, Any], lang: str) -> str:
    """开轮状态会重置。按实际待提交项与本轮档案来源提供事实，不附提案正文。"""
    area = _AREAS.get(_key(session))
    pending = area and area["data_root"] == _root(session) and _pending_items(area)
    unavailable = temporary_selected(session) or not session.get("patient_live")
    if lang == "en":
        note = "Entries await submission." if pending else "No entries await submission."
        if unavailable:
            note += (
                " The permanent record is unavailable this turn. For a permanent record lookup, "
                "say only that you cannot check it, omitting temporary details. For a temporary profile lookup, use 临时档案."
            )
    else:
        note = "确认区有待提交条目。" if pending else "确认区无待提交条目。"
        if unavailable:
            note += "当前无法核对固定档案。若只问其中的记录，仅说明无法核对，不提临时内容，不断言未记录。若问临时档案，按临时档案回答。"
    return note


def status_of(session: dict[str, Any]) -> str:
    status = str(session.get("archive_status") or "none")
    if status not in _STATUSES:
        return "none"
    return status


def host_due(session: dict[str, Any], *, repo=None) -> bool:
    """间隔已满，且这一轮不是临时档案。不看回答模式的工具名单。"""
    if session.get("temp_archive_active"):
        return False
    if not _can_open(session):
        return False
    from tools.agent.session.context_cfg import load_context_config

    gap = int(load_context_config(repo=repo)["archive_change_gap"])
    return int(session["archive_change_idle"]) >= gap


def settle_idle(session: dict[str, Any], *, exit_ok: bool, called: bool) -> None:
    """跑过变更链就清零。没跑过且出口成功才加一。临时档案未切回时不加。"""
    if called:
        session["archive_change_idle"] = 0
    elif exit_ok and not session.get("temp_archive_active"):
        session["archive_change_idle"] = int(session["archive_change_idle"]) + 1
    from tools.agent.session.files import write_page

    write_page(session)


def after_answer(
    session: dict[str, Any],
    dialog_id: int,
    spoken: str,
    *,
    answer_lang: str,
    complete_fn: Callable[..., str] | None,
    repo=None,
) -> None:
    """出口成功且模型这一轮没调用时，宿主再补一次。不替换已经出口的回答。"""
    called = False
    if spoken and host_due(session, repo=repo):
        called = True
        diagnostics.start_tool("host_archive_change", "periodic", {})
        _host_chain(
            session,
            dialog_id,
            answer_lang=answer_lang,
            complete_fn=complete_fn,
            repo=repo,
        )
        status = status_of(session)
        diagnostics.finish_tool(status, result=confirm_payload(session) if status == "proposed" else None)
    settle_idle(session, exit_ok=bool(spoken), called=called)


def run_model_change(
    session: dict[str, Any],
    dialog_id: int,
    *,
    query: str,
    answer_lang: str,
    complete_fn: Callable[..., str] | None,
    repo=None,
    points: str = "",
    chosen: str = "model_archive_change",
) -> None:
    """主 agent 选了 model_archive_change。当轮原句由宿主传入，不由模型交。"""
    _run_model_chain(
        session,
        dialog_id,
        query=query,
        points=points,
        chosen=chosen,
        answer_lang=answer_lang,
        complete_fn=complete_fn,
        repo=repo,
    )
    settle_idle(session, exit_ok=False, called=True)


def reject_model_write(session: dict[str, Any], dialog_id: int) -> None:
    """模型点了 archive_write 也不写文件。写入只发生在用户勾选之后。"""
    session["archive_status"] = "failed"


def submit_confirm(
    session: dict[str, Any],
    *,
    checked: list[str],
    custom: str,
    answer_lang: str,
    complete_fn: Callable[..., str] | None,
    repo=None,
) -> None:
    """自定义框为空才写入勾中的条目。有字则另起一句，只重排勾中字段。"""
    area = _AREAS.get(_key(session))
    if area is None:
        raise ArchiveError("没有待确认的条目")
    labels = {str(item) for item in checked}
    known = {item["label"] for item in area["items"]}
    for label in labels:
        if label not in known:
            diagnostics.proposal_event(area, "rejected")
            raise ArchiveError(f"确认区没有 {label}")
    if area.get("committed"):
        # 上次已提交的条目只能补记账。即使这次多选了别的字段也不能重复追加。
        written = _finish_confirm(session, area)
        labels -= written
        if not labels:
            return
        area = _AREAS[_key(session)]
    # 页面按标签勾选，档案按提案原顺序逐条追加。同标签甚至同值也可能是多次测量。
    picked = [item for item in area["items"] if item["label"] in labels]
    text = str(custom or "").strip()
    if text:
        if not labels:
            diagnostics.proposal_event(area, "rejected")
            raise ArchiveError("先勾选要改的条目")
        _rearrange(
            session, area, picked, text,
            answer_lang=answer_lang, complete_fn=complete_fn, repo=repo,
        )
        return
    if not labels:
        diagnostics.proposal_event(area, "skipped")
        return
    _write_checked(session, area, picked, lang=answer_lang)


def _host_chain(
    session: dict[str, Any],
    dialog_id: int,
    *,
    answer_lang: str,
    complete_fn: Callable[..., str] | None,
    repo=None,
) -> None:
    from tools.agent.session.progress import note_archive

    line = organizing_line(answer_lang, dialog_id)
    note_archive(line)
    try:
        _run_chain(
            session,
            dialog_id,
            answer_lang=answer_lang,
            complete_fn=complete_fn,
            repo=repo,
            model="host",
            tool="host_archive_change",
        )
    finally:
        note_archive("", done=True)


def _run_chain(
    session: dict[str, Any],
    dialog_id: int,
    *,
    answer_lang: str,
    complete_fn: Callable[..., str] | None,
    repo=None,
    model: str,
    tool: str,
) -> None:
    from tools.runtime.llm import complete

    call = complete_fn or complete
    failure_stage = "archive_materials_failed"
    try:
        archive, portrait = _materials(session)
        failure_stage = "archive_chain_failed"
        items = run_archive_change(
            archive, portrait, answer_lang=answer_lang, complete_fn=call, repo=repo,
        )
    except RunCancelled:
        raise
    except Exception:
        diagnostics.host_issues(failure_stage)
        drop_confirm(session)
        session["archive_status"] = "failed"
        return
    body = json.dumps({"items": items}, ensure_ascii=False)
    _ledger(session, dialog_id, items, model=model, message=body, tool=tool)
    if items:
        _put(session, dialog_id, items)
        return
    drop_confirm(session)
    session["archive_status"] = "empty"


def _run_model_chain(
    session: dict[str, Any],
    dialog_id: int,
    *,
    query: str,
    points: str,
    chosen: str,
    answer_lang: str,
    complete_fn: Callable[..., str] | None,
    repo=None,
) -> None:
    from tools.runtime.llm import complete

    call = complete_fn or complete
    recorded = {"points": points, "query": query, "chosen": chosen, "actual": "model_archive_change"}
    failure_stage = "archive_materials_failed"
    try:
        archive, portrait = _materials(session)
        failure_stage = "archive_chain_failed"
        kept, items = run_model_archive_change(
            archive, portrait, query=query, points=points,
            answer_lang=answer_lang, complete_fn=call, repo=repo,
        )
    except RunCancelled:
        raise
    except Exception:
        diagnostics.host_issues(failure_stage)
        drop_confirm(session)
        session["archive_status"] = "failed"
        return
    if kept == "keep":
        _ledger(
            session, dialog_id, [], model="llm_session_main",
            message=json.dumps({"points": "keep"}, ensure_ascii=False),
            tool="model_archive_change", args=recorded,
        )
        drop_confirm(session)
        session["archive_status"] = "empty"
        return
    if kept == "dropped":
        diagnostics.host_issues("archive_points_dropped")
        drop_confirm(session)
        session["archive_status"] = "failed"
        return
    body = json.dumps({"points": points, "items": items}, ensure_ascii=False)
    _ledger(
        session, dialog_id, items, model="llm_session_main",
        message=body, tool="model_archive_change", args=recorded,
    )
    _put(session, dialog_id, items)


def _rearrange(
    session: dict[str, Any],
    area: dict[str, Any],
    picked: list[dict[str, str]],
    text: str,
    *,
    answer_lang: str,
    complete_fn: Callable[..., str] | None,
    repo=None,
) -> None:
    from tools.agent.session.ledger import append_user_query
    from tools.agent.session.i18n import ARCHIVE_REVISED
    from tools.agent.session.reply import close_turn
    from tools.agent.session.theme import push_dialog
    from tools.runtime.llm import complete

    call = complete_fn or complete
    lines = [f"{item['label']}｜{item['before']}｜{item['after']}" for item in picked]
    if answer_lang == "en":
        system = (
            "Rearrange only the checked archive lines. Return one JSON object with items. "
            "Each item has string fields label, before, and after. "
            "Return one item per checked line in order. Keep every label and its count, including repeated labels."
        )
        user = "Rearrange only the checked archive lines.\nUser said: " + text + "\nChecked:\n" + "\n".join(lines)
    else:
        system = (
            "只重排已勾选的档案条目。只返回一个 JSON 对象，键是 items。每一项有 label、before、after，都是字符串。"
            "按原顺序逐条返回，保留各标签及其条数，同名记录也不能合并。"
        )
        user = "只重排已勾选的档案条目。\n用户说：" + text + "\n已勾选：\n" + "\n".join(lines)
    messages = [{"role": "system", "content": system}, {"role": "user", "content": user}]
    event_id = diagnostics.proposal_event(area, "revising", picked, messages=messages)
    try:
        with diagnostics.network_attempts("proposal", event_id, area=area):
            raw = call(messages, slot="llm_session_main", output_schema={"type": "object"}, repo=repo)
        diagnostics.proposal_event(area, "returned", picked, response=raw)
        replaced = _parse_rearrange(str(raw or ""), picked, answer_lang)
        merged = [
            {**item, "after": replaced[item["label"]].popleft()}
            if item["label"] in replaced else item
            for item in area["items"]
        ]
        dialog_id = push_dialog(session, text)
        append_user_query(session, dialog_id, text)
        _put(session, area["dialog_id"], merged, previous=area)
    except Exception as exc:
        state = "revision_cancelled" if isinstance(exc, RunCancelled) else "revision_failed"
        diagnostics.proposal_event(area, state, picked)
        raise
    diagnostics.proposal_event(area, "revised", picked, items=merged)
    # 此处只确认宿主已更新提案，模型无须再根据改写指令虚构一段正文。
    close_turn(
        session, ARCHIVE_REVISED.get(answer_lang, ARCHIVE_REVISED["zh"]), query=text,
        answer_lang=answer_lang, repo=repo, dialog_id=dialog_id, model="host",
    )


def _write_checked(
    session: dict[str, Any],
    area: dict[str, Any],
    picked: list[dict[str, str]],
    *,
    lang: str,
) -> None:
    diagnostics.proposal_event(area, "requested", picked, items=picked)
    try:
        write_archive_fields(
            str(session.get("user_id") or ""),
            data_root=_root(session),
            rows=[(item["label"], item["after"]) for item in picked],
            lang=lang,
            dialog_id=str(area["dialog_id"]),
            source="dialog",
            feedback={"session_id": session["session_id"], "operation_id": area["operation_id"],
                      "seq": session["next_seq"], "items": picked},
        )
    except ArchiveCommittedError:
        area["committed"] = picked
        diagnostics.proposal_event(area, "sync_uncertain", picked, items=picked)
        raise
    except Exception:
        diagnostics.proposal_event(area, "write_failed", picked)
        raise
    area["committed"] = picked
    diagnostics.proposal_event(area, "written", picked, items=picked)
    _finish_confirm(session, area)


@contextmanager
def _confirm_event(session: dict[str, Any], *, error: str = "档案已写入，重新提交可补记会话反馈") -> Iterator[None]:
    from tools.agent.session.ledger import rollback_failed_append

    try:
        with rollback_failed_append(session):
            yield
    except Exception as exc:
        raise ArchiveError(error) from exc


def _note_write(session: dict[str, Any], expected: str = "") -> None:
    """提交时记住本次调用的序号。跨进程恢复只补缺失的尾部，不重放写档。"""
    from tools.agent.health.archive import pending_feedback
    from tools.agent.session.ledger import append_feedback, append_tool_call

    with pending_feedback(*_key(session), data_root=_root(session)) as receipt:
        if receipt is None:
            if expected:
                raise ArchiveError("档案已写入，缺少补记凭据")
            return
        dialog = receipt["dialog_id"]
        args = {"operation_id": receipt["operation_id"]}
        count = session["next_seq"] - receipt["seq"]
        if (expected and expected != receipt["operation_id"]) or count not in (0, 1, 2):
            raise ArchiveError("档案补记操作或序号不符")
        if count:
            call = session["ledger"][-count]
            if (call["seq"] != receipt["seq"] or call["dialog_id"] != dialog or call["model"] != "host"
                    or call["type"] != "tools_call" or call["body"] != {"tool": "archive_write", "args": args}):
                raise ArchiveError("档案补记调用不符")
        if count == 2:
            reply = session["ledger"][-1]
            if (reply["dialog_id"] != dialog or reply["model"] != "host" or reply["type"] != "tool_feedback"
                    or reply["body"].get("tool") != "archive_write" or reply["body"].get("state") != "ok"):
                raise ArchiveError("档案补记反馈不符")
            return
        with _confirm_event(session):
            if not count:
                append_tool_call(session, dialog, "archive_write", args, model="host")
            body = json.dumps({"items": receipt["items"]}, ensure_ascii=False)
            append_feedback(session, dialog, "archive_write", "ok", body, model="host")


def _finish_confirm(session: dict[str, Any], area: dict[str, Any]) -> set[str]:
    picked = area["committed"]
    dialog_id = int(area["dialog_id"])
    try:
        _note_write(session, area["operation_id"])
    except ArchiveError:
        diagnostics.proposal_event(area, "note_failed", picked)
        raise
    diagnostics.proposal_event(area, "noted", picked)
    chosen = {item["label"] for item in picked}
    left = [item for item in area["items"] if item["label"] not in chosen]
    if left:
        _put(session, dialog_id, left, previous=area)
    else:
        drop_confirm_for(*_key(session))
    return chosen


def _ledger(
    session: dict[str, Any],
    dialog_id: int,
    items: list[dict[str, str]],
    *,
    model: str,
    message: str,
    tool: str,
    args: dict[str, Any] | None = None,
) -> None:
    """只接收完成的对照。提案和产生它的动作一起追加。"""
    from tools.agent.session.ledger import append_feedback, append_tool_call, rollback_failed_append

    with rollback_failed_append(session):
        append_tool_call(session, dialog_id, tool, args, model=model)
        append_feedback(session, dialog_id, tool, "ok", message, model=model)
        if items:
            body = json.dumps({"items": items}, ensure_ascii=False)
            append_feedback(session, dialog_id, "archive_proposal", "ok", body, model="llm_session_main")


def _parse_rearrange(
    raw: str, picked: list[dict[str, str]], lang: str,
) -> dict[str, deque[str]]:
    try:
        loaded = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise ArchiveError("重排没有返回 JSON") from exc
    rows = loaded.get("items") if isinstance(loaded, dict) else None
    if not isinstance(rows, list):
        raise ArchiveError("重排缺少 items")
    counts = Counter(item["label"] for item in picked)
    items = {label: deque() for label in counts}
    for row in rows:
        if not isinstance(row, dict):
            raise ArchiveError("重排条目不合法")
        label = row.get("label")
        before = row.get("before")
        after = row.get("after")
        if not all(isinstance(item, str) for item in (label, before, after)):
            raise ArchiveError("重排条目的 label、before、after 必须是字符串")
        if label not in items:
            raise ArchiveError("重排包含未勾选的标签")
        if not after.strip() and _classify_label(label, lang)[2] == "log":
            raise ArchiveError(f"重排后 {label} 记录不能空")
        # 旧值来自原提案，同标签多条按原顺序只替换新文。
        items[label].append(after)
    if any(len(items[label]) != count for label, count in counts.items()):
        raise ArchiveError("重排后各标签的条数必须保持不变")
    return items


def _materials(session: dict[str, Any]) -> tuple[dict[str, Any], dict[str, Any]]:
    user_id = str(session.get("user_id") or "")
    root = _root(session)
    if root is None or not _can_open(session):
        raise ArchiveError("还没有这个用户的固定档案")
    archive = open_archive(user_id, data_root=root)
    portrait = session.get("slots") if isinstance(session.get("slots"), dict) else {}
    return archive, portrait


def _can_open(session: dict[str, Any]) -> bool:
    try:
        _audience(session)
    except ArchiveError:
        return False
    return True


def _root(session: dict[str, Any]) -> Path | None:
    from tools.agent.session.files import resolve_root

    return resolve_root(session) if session.get("user_id") else None


def _audience(session: dict[str, Any]) -> str:
    user_id = str(session.get("user_id") or "")
    root = _root(session)
    if root is None:
        raise ArchiveError(f"还没有这个用户 {user_id}")
    return audience_for(user_id, root)


def _dismiss_confirm(query: str, items: list[dict[str, Any]], answer_lang: str) -> bool:
    """明确先不改，或这句没有点名待确认的标签，就清掉确认区。"""
    text = str(query or "").strip()
    phrases = _DEFER_PHRASES["en"] if answer_lang == "en" else _DEFER_PHRASES["zh"]
    haystack = text.lower() if answer_lang == "en" else text
    if any(phrase in haystack for phrase in phrases):
        return True
    for item in items:
        label = str(item.get("label") or "").strip()
        if label and label in text:
            return False
    return True


def _key(session: dict[str, Any]) -> tuple[str, str]:
    return (str(session.get("user_id") or ""), str(session.get("session_id") or ""))


def _put(session: dict[str, Any], dialog_id: int, items: list[dict[str, str]], *, previous=None) -> None:
    if previous is None and _key(session) in _AREAS:
        drop_confirm(session)
    session["archive_status"] = "proposed"
    _AREAS[_key(session)] = {
        "proposal_origin": previous.get("proposal_origin") if previous else diagnostics.proposal_origin(),
        "dialog_id": int(dialog_id), "items": list(items), "operation_id": uuid4().hex,
        "turn_snapshot": session.get("turn_snapshot"), "data_root": _root(session),
    }


def restore_pending_turn(session: dict[str, Any]) -> None:
    """重载同一会话时，重新关联进程内的确认区与开轮快照。"""
    area = _AREAS.get(_key(session))
    if area and area["data_root"] == _root(session):
        session["archive_status"] = "proposed"
        if area.get("turn_snapshot") is not None:
            session["turn_snapshot"] = area["turn_snapshot"]


def pending_sessions(user_id: str, data_root: Path) -> list[dict[str, Any]]:
    """枚举本用户等待确认的会话，退出时不能激活或改写其他会话。"""
    pending = []
    for (uid, sid), area in _AREAS.copy().items():
        if uid == user_id and area["data_root"] == data_root and area["items"]:
            session = {"user_id": uid, "session_id": sid, "data_root": str(data_root)}
            restore_pending_turn(session)
            pending.append(session)
    return pending
