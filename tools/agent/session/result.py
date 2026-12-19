"""会话返回包、窗口原文和急症第一行。"""
from __future__ import annotations

from contextlib import contextmanager
from contextvars import ContextVar
from typing import Any

from tools.agent.clock import strip_stamp
from tools.agent.session.diagnostics import SummaryEvent, network_attempts
from tools.agent.session.i18n import EMERGENCY_LEAD as _EMERGENCY_LEADS
from tools.agent.session.kit import portrait_facts
from tools.agent.session.ledger import visible_dialog
from tools.agent.session.log import append_session_log
from tools.agent.session.portrait import format_pending_query
from tools.agent.session.theme import flat_portrait

FOLLOWUP_TOOLS = ("cache_query", "execute")
# 急症第一行。措辞在 i18n，不进 yaml。
EMERGENCY_LEAD = _EMERGENCY_LEADS["zh"]

# None 表示独立构建，不在主会话轮次内。每轮首次失败后暂停，退出时恢复外层状态。
_summary_paused: ContextVar[bool | None] = ContextVar("summary_paused", default=None)


@contextmanager
def summary_turn():
    token = _summary_paused.set(False)
    try:
        yield
    finally:
        _summary_paused.reset(token)


def prefix_emergency(answer: str, query: str, marks: list[str]) -> str:
    """问句命中任一急症词，且答案还不是固定句开头时，把固定句放在第一行。"""
    text = str(answer or "")
    if any(str(mark) and str(mark) in str(query or "") for mark in marks):
        if not text.startswith(EMERGENCY_LEAD):
            text = EMERGENCY_LEAD + "\n" + text
    return text



def _trace_line(tracer, text: str) -> None:
    """过程日志。前端和终端都读 tracer.line。"""
    if tracer is None:
        return
    tracer.line(text)


def _window_query(pending: list[str], fallback: str) -> str:
    """单句用原文，多句才编号。"""
    rows = [str(item).strip() for item in pending if str(item).strip()]
    if not rows:
        return str(fallback or "")
    if len(rows) == 1:
        return rows[0]
    return format_pending_query(rows)


def _prior_query(state: dict[str, Any], dialog_id: int) -> str:
    rows = [
        row
        for row in state["queries"]
        if int(row["dialog_id"]) < int(dialog_id)
    ]
    if not rows:
        return ""
    return str(rows[-1]["text"])


def _summary_prompt(repo) -> str:
    """摘要提示词按会话语言取。缺场景即失败。"""
    from tools.agent.session.context_cfg import context_prompt
    from tools.agent.thought_chain.config import load_agent, loop_lang

    lang = loop_lang(load_agent(repo=repo))
    if lang not in {"zh", "en"}:
        lang = "zh"
    return context_prompt("summary", lang, repo=repo)


def _dialog_lines(events: list[dict[str, Any]], *, supplement: bool = False) -> list[str]:
    """窗口和摘要保留原时间行，临时回补沿用对话号和去时间行的格式。"""
    lines = []
    for item in events:
        body = item["body"]
        is_user = item["type"] == "user_query"
        text = str(body.get("text" if is_user else "message") or "")
        if not text:
            continue
        if supplement:
            label = "用户" if is_user else "已通过回答"
            lines.append(f"- 对话 {item['dialog_id']} {label} | {strip_stamp(text)}")
        else:
            label = "user_query" if is_user else "已通过回答"
            lines.append(f"- {label} | {text}")
    return lines


def _fold_one(previous: str, events: list[dict[str, Any]], *, repo, complete_fn, record: SummaryEvent) -> str:
    """仅压缩可见对话。没有出口回答时明确说明，不能把用户请求当成完成记录。"""
    from tools.runtime.llm import complete

    lines = [f"上一份摘要：{previous or '（无）'}"]
    lines.extend(_dialog_lines(events))
    if not any(item["type"] == "tool_feedback" for item in events):
        lines.append("本句没有对用户展示的回答。")
    user = "\n".join(lines)

    call = complete_fn or complete
    messages = [
        {"role": "system", "content": _summary_prompt(repo)},
        {"role": "user", "content": user},
    ]
    record.save("running", messages=[dict(m) for m in messages], response=None)
    with network_attempts("summary", getattr(record, "seq", None)):
        text = call(messages, slot="llm_session_main", repo=repo)
    record.save("returned", response=text)
    return str(text or "").strip()


def _fold_slid_rows(session: dict[str, Any], prior_ids: list[int], n: int, *, repo, complete_fn, stage) -> None:
    """窗口外、且尚未折过的句子，按 dialog_id 从小到大逐句折叠。"""
    from tools.runtime.llm import RunCancelled
    from tools.agent.session.files import write_summary

    if len(prior_ids) <= n or _summary_paused.get():
        return
    stored = session.get("dialog_summary") or {}
    through = int(stored.get("through_dialog_id") or 0)
    text = str(stored.get("text") or "")
    for dialog_id in prior_ids[:-n]:
        if int(dialog_id) <= through:
            continue
        record = SummaryEvent(session, stage, prior_ids, n, through, target=dialog_id)
        try:
            folded = _fold_one(text, visible_dialog(session, dialog_id), repo=repo,
                               complete_fn=complete_fn, record=record)
        except RunCancelled:
            record.save("cancelled")
            raise
        except Exception:
            record.save("failed")
            folded = ""
        else:
            if not folded:
                record.save("blank")
        if not folded:
            if _summary_paused.get() is not None:
                _summary_paused.set(True)
            return
        try:
            write_summary(session, summary={"text": folded, "through_dialog_id": int(dialog_id)})
        except Exception:
            record.save("save_failed")
            raise
        through = int(dialog_id)
        record.save("saved", saved_text=folded)
        text = folded


def _context_user_id(session: dict[str, Any]) -> str:
    """会话上的 user_id。空字符串表示这一轮没有绑定用户。"""
    return str(session.get("user_id") or "").strip()


def build_model_context(
    session: dict[str, Any],
    dialog_id: int,
    audience: str,
    *,
    repo=None,
    complete_fn=None,
    current_query: str | None = None,
    stage: str = "choice",
) -> dict[str, Any]:
    """从总表派生送进主 agent 的材料。不改总表。"""
    from tools.agent.session.context_cfg import load_context_config
    from tools.agent.session.errors import SessionError
    from tools.agent.thought_chain.patient import slots_to_patient

    from tools.agent.session.ledger import dialog_ids, events_of

    ids = [item for item in dialog_ids(session) if item <= int(dialog_id)]
    if int(dialog_id) not in ids:
        raise SessionError(f"本会话没有 dialog_id={int(dialog_id)}")
    n = int(load_context_config(repo=repo)["visible_turns"])
    _fold_slid_rows(session, ids, n, repo=repo, complete_fn=complete_fn, stage=stage)
    window = [visible_dialog(session, item) for item in ids[-n:]]
    user_query = ""
    for item in events_of(session, dialog_id):
        if item.get("type") == "user_query":
            user_query = strip_stamp(str((item.get("body") or {}).get("text") or ""))
            break
    patient = ""
    live = session.get("patient_live")
    if live:
        _, patient, _ = slots_to_patient(
            live, query=user_query if current_query is None else current_query, repo=repo, lang="zh",
        )
    summary = ""
    stored = session.get("dialog_summary") or {}
    if len(ids) > n and stored.get("text"):
        summary = str(stored["text"])
    return {
        "user_id": _context_user_id(session),
        "audience": audience,
        "user_query": user_query,
        "patient": patient,
        "dialog_summary": summary,
        "window": window,
    }


def peek_model_context(session: dict[str, Any], audience: str = "public", *, repo=None) -> dict[str, Any]:
    """调试页看的那份上下文。只读当前滑窗和摘要，不再折一次。"""
    from tools.agent.session.context_cfg import load_context_config
    from tools.agent.session.ledger import dialog_ids, events_of

    ids = dialog_ids(session)
    n = int(load_context_config(repo=repo)["visible_turns"])
    window = [visible_dialog(session, item) for item in ids[-n:]]
    stored = session.get("dialog_summary") or {}
    summary = str(stored.get("text") or "") if len(ids) > n else ""
    user_query = ""
    if ids:
        for item in events_of(session, ids[-1]):
            if item.get("type") == "user_query":
                user_query = strip_stamp(str((item.get("body") or {}).get("text") or ""))
                break
    return {
        "user_id": _context_user_id(session),
        "audience": audience,
        "user_query": user_query,
        "dialog_summary": summary,
        "visible_turns": n,
        "window": window,
    }


def _supplement_lines(session: dict[str, Any], ids: list[int], n: int, stage: str) -> list[str]:
    """只回补摘要与当前窗口之间的缺口，最多再给一个窗口的用户原话和已通过回答。"""
    through = int((session.get("dialog_summary") or {}).get("through_dialog_id") or 0)
    if len(ids) <= n or ids[-n - 1] <= through:
        return []
    missing = [i for i in ids[:-n] if i > through]
    omitted, supplement = missing[:-n], missing[-n:]
    lines = ["尚未归入摘要的历史对话："]
    if omitted:
        lines.append(f"更早的未摘要对话未展示 {len(omitted)} 条（对话号 {omitted[0]} 至 {omitted[-1]}）")
    for dialog_id in supplement:
        lines.extend(_dialog_lines(visible_dialog(session, dialog_id), supplement=True))
    record = SummaryEvent(session, stage, ids, n, through, supplement=supplement, omitted=len(omitted))
    record.save("supplement", supplement="\n".join(lines))
    return lines


def format_model_context(
    session: dict[str, Any], query: str, audience: str, *, repo=None, complete_fn=None, stage="choice",
) -> str:
    """给主 agent 的提示附上滑窗。当前句还没入总表时，窗口只含更早的行。"""
    from tools.agent.session.ledger import dialog_ids

    # 内容相同的跨轮输入仍使用最新窗口，不按原文回溯旧的对话号。
    ids = dialog_ids(session)
    if ids:
        ctx = build_model_context(
            session, int(ids[-1]), audience, repo=repo, complete_fn=complete_fn, current_query=query, stage=stage,
        )
    else:
        patient = ""
        live = session.get("patient_live")
        if live:
            from tools.agent.thought_chain.patient import slots_to_patient
            _, patient, _ = slots_to_patient(
                live, query=query, repo=repo, lang="zh",
            )
        ctx = {
            "user_id": _context_user_id(session),
            "audience": audience,
            "patient": patient,
            "dialog_summary": "",
            "window": [],
        }
    user_id = str(ctx.get("user_id") or "").strip() or "（无）"
    lines = [f"用户：{user_id}", f"受众：{ctx['audience']}"]
    if ctx["patient"]:
        from tools.agent.change_chain.host import temporary_selected

        lines.append(("临时档案：" if temporary_selected(session) else "固定槽：") + ctx["patient"])
    if ctx["dialog_summary"]:
        lines.append("对话摘要：" + ctx["dialog_summary"])
    if ctx["window"]:
        # 只要发生滑出，窗口长度就等于本次实际读取的 context.visible_turns。
        lines.extend(_supplement_lines(session, ids, len(ctx["window"]), stage))
        lines.append("滑窗：")
        for events in ctx["window"]:
            lines.extend(_dialog_lines(events))
    return "\n".join(lines)


def _log(session, dialog_id, query, host, agent, log_dir) -> dict[str, Any]:
    record = {
        "session_id": session["session_id"],
        "dialog_id": dialog_id,
        "query": query,
        "host": host,
        "agent": agent,
    }
    if log_dir is not None:
        append_session_log(session["session_id"], record, log_dir=log_dir)
    return record


def _pack(
    session,
    *,
    status,
    intent,
    followup,
    projected,
    messages,
    review,
    record,
    run_chain,
    mode,
    prior_query,
    raw,
    harness,
    portrait=None,
) -> dict[str, Any]:
    portrait = portrait if portrait is not None else flat_portrait(session, "current")
    return {
        "status": status,
        "pending_replies": list(session["pending_replies"]),
        "mode": mode,
        "portrait_intent": intent,
        "followup": followup,
        "current_echo": portrait_facts(portrait) if status == "filled" else None,
        "portrait": portrait,
        "previous_echo": list(session["queries"]),
        "last_echo": session["queries"][-1] if session["queries"] else None,
        "last_portrait": portrait,
        "opening_recall": session.get("opening_recall") or {},
        "appended_recall": session.get("appended_recall") or {},
        "prior_query": prior_query,
        "projected": projected,
        "messages": messages,
        "rethink_pre_review": review,
        "run_chain": run_chain,
        "slot_ledger": session["slots"],
        "session": session,
        "session_id": session["session_id"],
        "dialog_id": int(session["queries"][-1]["dialog_id"]) if session.get("queries") else 0,
        "recall_bucket": list(session["recall"]),
        "hint_collections": list(session.get("hint_collections") or []),
        "log_record": record,
        "model_raw": raw,
        "harness": harness,
    }
