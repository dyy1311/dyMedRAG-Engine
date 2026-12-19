"""医疗轮次入口：记账、按模式执行。具体步骤在邻接模块。"""
from __future__ import annotations

from functools import cache
from pathlib import Path
from typing import Any, Callable

from tools.agent.clock import prefix_stamp
from tools.agent.session.chain_fill import _execute_chain
from tools.agent.session.errors import SessionError
from tools.agent.session.ledger import (
    append_feedback,
    append_stamped_feedback,
    append_tool_call,
    append_user_query,
    bind_user,
    ensure_user_event,
    rollback_failed_append,
    touch_page,
)
from tools.agent.session.modes import _require_mode_tool
from tools.agent.session.probe_trace import ProbeTrace
from tools.agent.session.result import (
    FOLLOWUP_TOOLS,
    _log,
    _pack,
    _prior_query,
)
from tools.agent.session.theme import new_session, push_dialog
from tools.agent.thought_chain.config import load_agent

# 对外仍用原来的名字。实现已按职责拆开。
from tools.agent.session.ledger import read_ledger
from tools.agent.session.lookup import read_portrait, read_recall
from tools.agent.session.main_turn import run_main_turn
from tools.agent.session.modes import run_rapid_turn
from tools.agent.session.reply import answer_non_medical
from tools.agent.session.result import EMERGENCY_LEAD, prefix_emergency

__all__ = [
    "FOLLOWUP_TOOLS",
    "EMERGENCY_LEAD",
    "answer_non_medical",
    "cache_query",
    "execute",
    "prefix_emergency",
    "read_ledger",
    "read_portrait",
    "read_recall",
    "run_main_turn",
    "run_rapid_turn",
]


def _current_query(session: dict[str, Any], dialog_id: int, text: str) -> None:
    """仅允许主循环复用刚登记的当前句，不能回写更早的轮次。"""
    queries = session.get("queries") or []
    if not queries or queries[-1]["dialog_id"] != dialog_id or queries[-1]["text"].strip() != text:
        raise SessionError("对话号与当前原话不符")


def cache_query(
    *,
    query: str,
    repo: Path | None = None,
    session: dict[str, Any] | None = None,
    log_dir: Path | None = None,
    user_id: str | None = None,
    data_root: Path | None = None,
    model: str = "llm_session_main",
    dialog_id: int | None = None,
) -> dict[str, Any]:
    """把本句原文记入会话窗口。不轮转，不检索。"""
    if session is None:
        session = new_session(repo=repo, user_id=user_id, data_root=data_root)
    else:
        bind_user(session, user_id, data_root=data_root)
    text = str(query or "").strip()
    if dialog_id is None:
        dialog_id = push_dialog(session, text)
        append_user_query(session, dialog_id, text)
    else:
        _current_query(session, dialog_id, text)
    from tools.agent.session.progress import note_cache

    note_cache(text)
    with rollback_failed_append(session):
        append_tool_call(session, dialog_id, "cache_query", model=model)
        append_feedback(session, dialog_id, "cache_query", "ok", "", model=model)
    session.setdefault("pending_replies", []).append(text)
    record = _log(session, dialog_id, text, [], [], log_dir)
    return _pack(
        session, status="buffering", intent=None, followup={},
        projected="", messages=[], review=None, record=record, run_chain=False,
        mode="turn", prior_query=_prior_query(session, dialog_id),
        raw={}, harness=None,
    )


def remember_query(session: dict[str, Any] | None, query: str, *, repo: Path | None) -> dict[str, Any]:
    """本句尚未在会话窗口里时，补记一行。已经记过的原句不重复追加。"""
    text = str(query or "").strip()
    if session is None:
        session = new_session(repo=repo)
    if not text:
        return session
    pending = [str(item).strip() for item in (session.get("pending_replies") or []) if str(item).strip()]
    if text in pending:
        return session
    push_dialog(session, text)
    session.setdefault("pending_replies", []).append(text)
    return session


def execute(
    *,
    query: str = "",
    patient: dict[str, Any] | None = None,
    mode: str = "chain",
    fill_mode: str = "comprehensive",
    intent: str = "medical",
    audience: str = "public",
    answer_lang: str = "zh",
    repo: Path | None = None,
    complete_fn: Callable[..., str] | None = None,
    tracer=None,
    session: dict[str, Any] | None = None,
    log_dir: Path | None = None,
    probe_trace: ProbeTrace | None = None,
    reasoning_effort: str | None = None,
    enable_thinking: bool | None = None,
    answer_mode: str | None = None,
    user_id: str | None = None,
    data_root: Path | None = None,
    chosen: str | None = None,
    dialog_id: int | None = None,
) -> dict[str, Any]:
    """执行窗口里的原文。传入 query 时先把这句补进窗口，不必事先记账。"""
    del probe_trace
    if mode not in {"direct", "chain"}:
        raise SessionError("execute 模式必须是 direct|chain")
    if intent != "medical":
        raise SessionError("非医疗句不进入执行")
    if answer_mode is not None:
        _require_mode_tool(answer_mode, f"execute({mode})", repo=repo)
    if session is None:
        session = new_session(repo=repo, user_id=user_id, data_root=data_root)
    else:
        bind_user(session, user_id, data_root=data_root)
    if dialog_id is None:
        session = remember_query(session, query, repo=repo)
        dialog_id = int(session["queries"][-1]["dialog_id"])
    else:
        _current_query(session, dialog_id, query.strip())
        session.setdefault("pending_replies", []).append(query.strip())
    query_text = str(query or "").strip() or str(session["queries"][-1]["text"])
    ensure_user_event(session, dialog_id, query_text)
    tool_name = f"execute({mode})"
    call_args = {"chosen": tool_name if chosen is None else chosen, "actual": tool_name}
    _keep_patient_snapshot(session, patient)
    if not any(str(item).strip() for item in (session.get("pending_replies") or [])):
        raise SessionError("会话窗口是空的")
    if mode == "direct":
        from tools.agent.no_thought_chain.chain import execute_direct

        out = execute_direct(
            patient=patient,
            answer_lang=answer_lang,
            repo=repo,
            complete_fn=complete_fn,
            tracer=tracer,
            session=session,
            log_dir=log_dir,
            reasoning_effort=reasoning_effort,
            enable_thinking=enable_thinking,
        )
    else:
        # 在执行器的回滚范围内首次读取，反馈沿用本次执行的同一份配置。
        @cache
        def chain_config() -> dict[str, Any]:
            return load_agent(repo=repo)

        out = _execute_chain(
            chain_config=chain_config,
            patient=patient,
            fill_mode=fill_mode,
            audience=audience,
            answer_lang=answer_lang,
            repo=repo,
            complete_fn=complete_fn,
            tracer=tracer,
            session=session,
            log_dir=log_dir,
            reasoning_effort=reasoning_effort,
            enable_thinking=enable_thinking,
        )
    dialog_id = int(out.get("dialog_id") or session["queries"][-1]["dialog_id"])
    raw = out.get("model_raw") or {}
    if out.get("status") == "filled":
        message = _chain_feedback(session, chain_config()) if mode == "chain" else str(raw.get("answer") or "")
        model_name = "llm_for_thought_chain" if mode == "direct" else "llm_analysis_chain"
        out["tool_message"] = prefix_stamp(message)
        with rollback_failed_append(session):
            append_tool_call(session, dialog_id, tool_name, call_args)
            append_stamped_feedback(session, dialog_id, tool_name, "ok", out["tool_message"], model=model_name)
    else:
        # 当轮起草和授权诊断仍需要本次错误，不能从总账取同名旧反馈。
        out["tool_message"] = prefix_stamp(str(raw.get("error") or ""))
    touch_page(session)
    out["projected"] = ""
    return out


def _chain_feedback(session: dict[str, Any], agent: dict[str, Any] | None = None) -> str:
    """只交总结和实际追问，追问步的宿主提示留在原画像里。"""
    from tools.agent.session.theme import flat_portrait
    from tools.agent.thought_chain.prompt import is_host_skip, slot_text

    from tools.agent.session import retrieval_history

    flat = flat_portrait(session, "current")
    if agent is None:
        agent = load_agent()
    if is_host_skip(slot_text(flat, "summary.if_next"), agent):
        flat["summary"].pop("if_next")
    retrieval_history.feedback(flat)
    parts = [
        slot_text(flat, "summary.final_summary"),
        slot_text(flat, "summary.if_next"),
    ]
    return "\n".join(part for part in parts if part)


def _keep_patient_snapshot(session: dict[str, Any], patient: dict[str, Any] | None) -> None:
    """开跑时记下当时的固定槽。只记账不写这份快照。"""
    import copy

    if patient:
        session["patient_live"] = copy.deepcopy(patient)
    if session.get("patient_live"):
        session["patient_snapshot"] = copy.deepcopy(session["patient_live"])
    from tools.agent.change_chain.host import mark_temp_used
    mark_temp_used(session)
