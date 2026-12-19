"""非医疗回答，以及工具结果之后写给用户的话。"""
from __future__ import annotations

from pathlib import Path
from typing import Any, Callable

from tools.agent.label_ids import label_ids_in_text
from tools.agent.session import diagnostics
from tools.agent.session.progress import answer_delta
from tools.agent.session.i18n import ANSWER_LANGUAGE
from tools.agent.session.ledger import (
    append_feedback,
    append_user_query,
    bind_user,
    rollback_failed_append,
    visible_message,
)
from tools.agent.session.result import _pack, _prior_query
from tools.agent.session.theme import new_session, push_dialog
from tools.agent.thought_chain.config import load_agent


def record_execution_reply(out: dict[str, Any], spoken: str) -> None:
    """保留执行工具的结果，轮次状态以出口是否通过为准。"""
    out["execution_status"] = out["status"]
    out["projected"] = spoken
    out["status"] = "filled" if spoken else "failed"


def _main_line(
    query: str,
    *,
    repo,
    answer_lang: str,
    complete_fn: Callable[..., str] | None,
    reason: str,
    previous: str,
    session: dict[str, Any] | None = None,
    audience: str = "public",
) -> str:
    """直接起草，带当前会话上下文，不主动回看总账。"""
    from tools.runtime.llm import complete

    from tools.agent.session.context_cfg import user_facing_prompt

    lang = answer_lang if answer_lang in {"zh", "en"} else "zh"
    system = user_facing_prompt("non_medical", lang, repo=repo)
    user = "原话：\n" + str(query or "").strip()
    if session is not None:
        from tools.agent.session.result import format_model_context
        user += "\n" + format_model_context(
            session, query, audience, repo=repo, complete_fn=complete_fn, stage="rewrite" if reason else "draft",
        )
    if reason:
        user += "\n上一份被拒绝：" + reason + "\n改写，不要再出现被拒绝的句子。\n上一份：\n" + previous
    call = complete_fn or complete
    return _generate_draft(
        call, system, user, session=session, lang=lang, repo=repo, rewrite=bool(reason),
    )


def _generate_draft(call: Callable[..., str], system: str, user: str, *, session, lang, repo, rewrite=False) -> str:
    """只收集内部草稿，用户可见正文在 close_turn 通过后发布。"""
    if session is not None:
        from tools.agent.change_chain.host import archive_reply_note

        system += "\n" + archive_reply_note(session, lang)
    # 外语材料可能占据整个窗口。只给本次起草或改写追加语言标签。
    user += "\n\n" + ANSWER_LANGUAGE[lang]
    messages = [{"role": "system", "content": system}, {"role": "user", "content": user}]
    raw = diagnostics.call_reply(call, messages, rewrite=rewrite, slot="llm_session_main", repo=repo)
    return str(raw or "").strip()


def _same_words(left: str, right: str) -> bool:
    """去掉空白后相同，就算原样复述。"""
    return "".join(str(left).split()) == "".join(str(right).split())


def close_turn(
    session: dict[str, Any],
    draft: str,
    *,
    query: str,
    answer_lang: str,
    repo: Path | None,
    dialog_id: int,
    model: str = "llm_session_main",
    material_ids: set[str] | None = None,
) -> tuple[str, str]:
    """只记录宿主放行的全文。保留旧调用参数 model，拒稿和原因由当轮改写及诊断处理。"""
    from tools.agent.session.exit import apply_exit

    marks = list(load_agent(repo=repo)["loop"]["emergency_marks"])
    passed, reason = apply_exit(draft, query=query, marks=marks, answer_lang=answer_lang,
                                material_ids=material_ids)
    if passed:
        with rollback_failed_append(session):
            append_feedback(session, dialog_id, "exit", "ok", passed, model="host")
        diagnostics.reply_checked(visible=passed)
        answer_delta(passed)
        return passed, ""
    diagnostics.reply_checked(reason=reason)
    return "", reason


def _rewrite_rejected(
    *,
    query: str,
    material: str,
    previous: str,
    reason: str,
    phrase: str,
    scene: str,
    lang: str,
    repo: Path | None,
    call: Callable[..., str],
    session: dict[str, Any] | None = None,
    audience: str = "public",
    complete_fn: Callable[..., str] | None = None,
) -> str:
    """出口没过。把被拒正文、原因和已有材料交给主 agent 改写。不调用 execute，不进入思考链。"""
    from tools.agent.session.context_cfg import context_prompt, user_facing_prompt

    system = user_facing_prompt(scene, lang, repo=repo) + "\n" + context_prompt("exit_rewrite", lang, repo=repo)
    user = f"原话：{query}\n材料：{material or '（无）'}\n上一份被拒绝：{reason}"
    if phrase:
        user += f"\n命中：{phrase}"
    user += f"\n上一份：\n{previous}"
    if session is not None:
        from tools.agent.session.result import format_model_context

        user += "\n" + format_model_context(
            session, query, audience, repo=repo, complete_fn=complete_fn, stage="rewrite",
        )
    return _generate_draft(
        call, system, user, session=session, lang=lang, repo=repo, rewrite=True,
    )


def speak_and_close(
    session: dict[str, Any],
    query: str,
    material: str,
    *,
    answer_lang: str,
    repo: Path | None,
    complete_fn: Callable[..., str] | None,
    dialog_id: int,
    audience: str = "public",
    failed: bool = False,
    guidance: bool = False,
) -> str:
    """主 agent 写成给用户的话，并走出口。执行失败时只说明本轮没有收口。"""
    from tools.agent.session.progress import stage
    from tools.runtime.llm import complete

    from tools.agent.session.context_cfg import user_facing_prompt

    lang = answer_lang if answer_lang in {"zh", "en"} else "zh"
    if failed:
        scene = "failed"
    elif guidance:
        scene = "guidance"
    elif audience == "professional":
        scene = "speak_professional"
    else:
        scene = "speak_public"
    from tools.agent.change_chain.host import status_of

    system = user_facing_prompt(scene, lang, repo=repo)
    call = complete_fn or complete

    # 初稿和改写共用本次工具结果。错误详情、原话和被拒稿都不能增加允许的编号。
    material_ids = None
    if failed:
        material_ids = set()
    elif not guidance:
        material_ids = label_ids_in_text(material, bare=True)

    # 写作和改写只接收宿主裁定的状态，确认区正文继续隔离。
    status = status_of(session)
    if status != "none":
        material = f"archive_status={status}\n{material}"
    stage("writing", "start")

    def once() -> str:
        user = f"原话：{query}\n材料：{material or '（无）'}"
        if session is not None:
            from tools.agent.session.result import format_model_context
            user += "\n" + format_model_context(
                session, query, audience, repo=repo, complete_fn=complete_fn, stage="draft",
            )
        return _generate_draft(
            call, system, user, session=session, lang=lang, repo=repo,
        )

    try:
        draft = once()
        visible, reason = close_turn(
            session, draft, query=query, answer_lang=answer_lang, repo=repo, dialog_id=dialog_id,
            material_ids=material_ids,
        )
        if visible:
            return visible
        from tools.agent.session.exit import matched_ban

        # 出口失败只改写。材料用这一轮已经拿到的思考链正文，不再执行。
        draft = _rewrite_rejected(
            query=query, material=material, previous=draft, reason=reason,
            phrase=matched_ban(draft), scene=scene, lang=lang, repo=repo, call=call,
            session=session, audience=audience, complete_fn=complete_fn,
        )
        visible, _ = close_turn(
            session, draft, query=query, answer_lang=answer_lang, repo=repo, dialog_id=dialog_id,
            material_ids=material_ids,
        )
        return visible
    finally:
        stage("writing", "done")


def answer_non_medical(
    *,
    query: str,
    answer_lang: str = "zh",
    repo: Path | None = None,
    complete_fn: Callable[..., str] | None = None,
    session: dict[str, Any] | None = None,
    tracer=None,
    user_id: str | None = None,
    data_root: Path | None = None,
    audience: str = "public",
) -> dict[str, Any]:
    """非医疗：主 agent 写一段，过 exit。不调用 cache_query，不改画像和召回。"""
    from tools.agent.session.progress import stage

    stage("writing", "start")
    try:
        return _answer_non_medical(
            query=query, answer_lang=answer_lang, repo=repo, complete_fn=complete_fn,
            session=session, tracer=tracer, user_id=user_id, data_root=data_root,
            audience=audience,
        )
    finally:
        stage("writing", "done")


def _answer_non_medical(
    *,
    query: str,
    answer_lang: str = "zh",
    repo: Path | None = None,
    complete_fn: Callable[..., str] | None = None,
    session: dict[str, Any] | None = None,
    tracer=None,
    user_id: str | None = None,
    data_root: Path | None = None,
    audience: str = "public",
) -> dict[str, Any]:
    if session is None:
        session = new_session(repo=repo, user_id=user_id, data_root=data_root)
    else:
        bind_user(session, user_id, data_root=data_root)
    if tracer is not None:
        tracer.line("# 主 agent 槽 llm_session_main\n")
    text = str(query or "").strip()
    dialog_id = push_dialog(session, text)
    append_user_query(session, dialog_id, text)
    draft = _main_line(
        query, repo=repo, answer_lang=answer_lang, complete_fn=complete_fn, reason="", previous="",
        session=session, audience=audience,
    )
    reason = "不要原样重复用户原话" if _same_words(draft, query) else ""
    passed = ""
    exit_reason = ""
    if reason:
        diagnostics.reply_checked(reason=reason, repeated=True)
    else:
        passed, exit_reason = close_turn(
            session, draft, query=query, answer_lang=answer_lang, repo=repo, dialog_id=dialog_id,
        )
    if not passed:
        from tools.agent.session.exit import matched_ban

        if reason:
            draft = _main_line(
                query, repo=repo, answer_lang=answer_lang, complete_fn=complete_fn,
                reason=reason, previous=draft, session=session, audience=audience,
            )
        else:
            from tools.runtime.llm import complete

            lang = answer_lang if answer_lang in {"zh", "en"} else "zh"
            draft = _rewrite_rejected(
                query=query, material="", previous=draft, reason=exit_reason or "出口未通过",
                phrase=matched_ban(draft), scene="non_medical", lang=lang, repo=repo,
                call=complete_fn or complete, session=session, audience=audience,
                complete_fn=complete_fn,
            )
        if _same_words(draft, query):
            diagnostics.reply_checked(reason="不要原样重复用户原话", repeated=True)
        else:
            passed, _ = close_turn(
                session, draft, query=query, answer_lang=answer_lang, repo=repo, dialog_id=dialog_id,
            )
    shown = visible_message(session, dialog_id)
    if not shown:
        return _pack(
            session, status="failed", intent=None, followup={}, projected="", messages=[],
            review=None, record={}, run_chain=False, mode="turn",
            prior_query=_prior_query(session, dialog_id),
            raw={"error": reason or "出口未通过", "draft": draft}, harness=None,
        )
    return _pack(
        session, status="filled", intent=None, followup={}, projected=shown, messages=[],
        review=None, record={}, run_chain=False, mode="turn",
        prior_query=_prior_query(session, dialog_id),
        raw={"draft": draft, "answer": shown}, harness=None,
    )
