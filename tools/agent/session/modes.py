"""回答模式名单：拒绝名单以外的工具，急速由宿主直接直答。"""
from __future__ import annotations

from pathlib import Path
from typing import Any, Callable

from tools.agent.session.errors import SessionError


def _require_mode_tool(answer_mode: str, tool: str, *, repo: Path | None) -> None:
    """名单里没有这件工具就拒绝。此时还没有轮转或检索。"""
    from tools.agent.session.context_cfg import load_context_config

    modes = load_context_config(repo=repo)["modes"]
    if answer_mode not in modes:
        raise SessionError(f"未知回答模式 {answer_mode}")
    if tool not in modes[answer_mode]:
        raise SessionError(f"{answer_mode} 不允许 {tool}")


def run_rapid_turn(
    *,
    query: str,
    patient: dict[str, Any] | None = None,
    fill_mode: str = "comprehensive",
    audience: str = "public",
    answer_lang: str = "zh",
    repo: Path | None = None,
    complete_fn: Callable[..., str] | None = None,
    tracer=None,
    session: dict[str, Any] | None = None,
    log_dir: Path | None = None,
    reasoning_effort: str | None = None,
    user_id: str | None = None,
    data_root: Path | None = None,
) -> dict[str, Any]:
    """急速：先判断医疗或非医疗。医疗句由宿主记账并立刻直答。"""
    from tools.agent.session import diagnostics
    from tools.agent.session.context_cfg import load_context_config
    from tools.agent.session.followup import cache_query, execute
    from tools.agent.session.main_turn import _choose_one
    from tools.agent.session.ledger import note_route
    from tools.agent.session.progress import stage
    from tools.agent.session.reply import answer_non_medical, record_execution_reply, speak_and_close

    modes = load_context_config(repo=repo)["modes"]
    if modes.get("rapid"):
        raise SessionError("rapid 的名单必须为空")
    stage("intake", "start", text=query)
    if session is not None:
        from tools.agent.change_chain.host import begin_turn
        begin_turn(session, query, answer_lang)
    intent, _tool, _args = _choose_one(
        query, [], repo=repo, answer_lang=answer_lang, complete_fn=complete_fn,
        session=session, audience=audience,
    )
    stage("intake", "done")
    if intent == "non_medical":
        out = answer_non_medical(
            query=query, answer_lang=answer_lang, repo=repo, complete_fn=complete_fn,
            session=session, tracer=tracer, user_id=user_id, data_root=data_root,
            audience=audience,
        )
        note_route(out["session"], int(out.get("dialog_id") or 0), "non_medical", [])
        from tools.agent.change_chain.host import after_answer
        after_answer(
            out["session"], int(out.get("dialog_id") or 0), str(out.get("projected") or ""),
            answer_lang=answer_lang, complete_fn=complete_fn, repo=repo,
        )
        return out
    diagnostics.start_tool("cache_query", "rapid", {"query": query})
    cached = cache_query(
        query=query, repo=repo, session=session, log_dir=log_dir, model="host",
        user_id=user_id, data_root=data_root,
    )
    diagnostics.finish_tool("ok")
    diagnostics.start_tool("execute(direct)", "rapid", {"query": query})
    out = execute(
        patient=patient,
        mode="direct",
        fill_mode=fill_mode,
        intent="medical",
        audience=audience,
        answer_lang=answer_lang,
        repo=repo,
        complete_fn=complete_fn,
        tracer=tracer,
        session=cached["session"],
        log_dir=log_dir,
        reasoning_effort=reasoning_effort,
        enable_thinking=False,
    )
    diagnostics.finish_tool("ok" if out.get("status") == "filled" else "failed", result=out.get("tool_message"))
    session = out["session"]
    spoken = speak_and_close(
        session, query, str(out.get("tool_message") or ""),
        answer_lang=answer_lang, repo=repo, complete_fn=complete_fn,
        dialog_id=int(out.get("dialog_id") or 0), audience=audience,
        failed=out.get("status") != "filled",
    )
    record_execution_reply(out, spoken)
    note_route(session, int(out.get("dialog_id") or 0), "medical", ["execute(direct)"])
    from tools.agent.change_chain.host import after_answer
    after_answer(
        session, int(out.get("dialog_id") or 0), spoken,
        answer_lang=answer_lang, complete_fn=complete_fn, repo=repo,
    )
    return out
