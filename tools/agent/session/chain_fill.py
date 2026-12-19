"""跑链：轮转、画像链、医学链和宿主回填。"""
from __future__ import annotations

from pathlib import Path
from typing import Any, Callable

from langgraph.errors import GraphRecursionError

from tools.agent.session.errors import SessionError
from tools.agent.session.result import _log, _pack, _prior_query, _trace_line, _window_query
from tools.agent.session.review import PORTRAIT_FACT_GROUPS, is_keep
from tools.agent.session.theme import (
    copy_last_into_current,
    dialog_stamp,
    flat_portrait,
    push_dialog,
    rotate_theme,
    seal_recall,
    write_state,
)
from tools.agent.thought_chain.prompt import drug_slot_names, is_host_skip, slot_text
from tools.runtime.llm import ProviderError


def _rewrite_llm_kwargs(
    agent: dict[str, Any],
    tracer,
    *,
    repo: Path | None,
    reasoning_effort: str | None,
    enable_thinking: bool | None,
) -> dict[str, Any]:
    """复写判断只点名槽，规格没有给这一步单独的槽，仍走 llm_for_thought_chain。"""
    from tools.agent.thought_chain.config import (
        apply_loop_overrides,
        loop_bool,
        loop_effort,
        loop_int,
        loop_thinking_budget,
    )

    apply_loop_overrides(
        agent,
        reasoning_effort=reasoning_effort,
        enable_thinking=enable_thinking,
    )
    kwargs: dict[str, Any] = {
        "output_schema": {"type": "object"},
        "repo": repo,
        "enable_thinking": loop_bool(agent, "enable_thinking"),
        "reasoning_effort": loop_effort(agent),
        "thinking_budget": loop_thinking_budget(agent),
        "timeout": loop_int(agent, "llm_timeout_sec"),
        "slot": "llm_for_thought_chain",
    }
    if tracer is not None:
        kwargs["on_delta"] = tracer.delta
    return kwargs


def _execute_chain(
    *,
    chain_config: Callable[[], dict[str, Any]],
    patient: dict[str, Any] | None,
    fill_mode: str,
    audience: str,
    answer_lang: str,
    repo: Path | None,
    complete_fn: Callable[..., str] | None,
    tracer,
    session: dict[str, Any],
    log_dir: Path | None,
    reasoning_effort: str | None,
    enable_thinking: bool | None,
) -> dict[str, Any]:
    """跑链：先轮转和画像链，再按医学 last 决定 full 或重写，然后检索并填槽。"""
    from tools.agent.session.kit import opening_query, plan_tables, union_collections
    from tools.agent.session.rethink import choose_rewrite
    from tools.agent.session.review import diff_for_choice, diff_for_model, rethink_pre_review
    from tools.agent.session.theme import restore_theme, snapshot_theme
    from tools.agent.thought_chain.config import ThoughtChainError
    from tools.agent.thought_chain.prompt import drug_slot_names
    from tools.route.chain import empty_chain
    from tools.agent.thought_chain.loop import run_thought_chain

    if fill_mode not in {"comprehensive", "detailed"}:
        raise SessionError("fill_mode 必须是 comprehensive|detailed")
    pending = [str(item).strip() for item in session["pending_replies"] if str(item).strip()]
    chain_query = _window_query(pending, pending[-1])
    if not session.get("queries"):
        for text in pending:
            push_dialog(session, text)
    dialog_id = int(session["queries"][-1]["dialog_id"])
    stamp = dialog_stamp(session["session_id"], dialog_id)
    host: list[dict[str, Any]] = []
    agent_log: list[dict[str, Any]] = []
    page = session
    snap = snapshot_theme(page)
    try:
        rotate_theme(page)
        agent_cfg = chain_config()
        # 轮转后 current 已空。个人画像链的 11 槽保持待填，不把上一轮正文铺进去，否则指针会直接 done。
        from tools.agent.session.progress import stage

        portrait_snap = empty_chain(agent=agent_cfg)
        stage("portrait", "start")
        portrait_out = run_thought_chain(
            query=chain_query, intent="medical", chain_id="portrait", patient=patient or {},
            snapshot=portrait_snap,
            host_note=_prior_personal_note(flat_portrait(page, "last"), chain_query, repo),
            repo=repo, complete_fn=complete_fn, tracer=tracer,
            reasoning_effort=reasoning_effort, enable_thinking=enable_thinking,
            chain=True,
        )
        from tools.agent.session.ledger import log_chain_turns

        log_chain_turns(page, dialog_id, portrait_out.get("turns"))
        stage("portrait", "done")
        _write_flat(
            page, portrait_out["portrait"], stamp,
            groups=PORTRAIT_FACT_GROUPS + ("drug_mention",),
        )
        review = rethink_pre_review(
            patient or {}, flat_portrait(page, "last"), flat_portrait(page, "current"), repo=repo,
        )
        drug = review["drug"]
        mention = review["mention"]
        drug_on = bool(mention["is_change"]) and bool(mention.get("current_echo"))
        order = [str(item) for item in agent_cfg["portrait"]["rewrite_order"]]
        drug_names = set(drug_slot_names(agent_cfg))
        last_flat = flat_portrait(page, "last")
        medical_empty = not _group_text(last_flat, ("mechanism", "diagnosis", "clinical", "summary"))
        if medical_empty:
            prompt_kind = "full"
            host_note = ""
            clear = [name for name in order if drug_on or name not in drug_names]
        else:
            prompt_kind = "rewrite"
            host_note = diff_for_model(review)
            choice_note = diff_for_choice(review)
            choice_order = [name for name in order if name not in drug_names]
            _trace_line(tracer, "# 宿主送给模型的差异\n" + choice_note)
            _trace_line(tracer, "# 复写判断")
            rewrite_kwargs = _rewrite_llm_kwargs(
                agent_cfg, tracer, repo=repo,
                reasoning_effort=reasoning_effort, enable_thinking=enable_thinking,
            )
            rewrite_kwargs["reasoning_effort"] = "low"
            named = choose_rewrite(
                query=chain_query, host_note=choice_note,
                complete_fn=complete_fn or _default_complete, order=choice_order,
                llm_kwargs=rewrite_kwargs,
            )
            chosen = set(named)
            if drug_on:
                chosen |= drug_names
            else:
                chosen -= drug_names
            clear = [name for name in order if name in chosen]
            shown = "、".join(named) if named else "（无）"
            _trace_line(tracer, "模型点名：" + shown)
            if list(clear) != list(named):
                adjusted = "、".join(clear) if clear else "（无）"
                _trace_line(tracer, "# 按药物规则实际重填\n" + adjusted)
            # 只清空面向用户的总结，让这一步会走到。上一轮正文放进 host_note，按新事实增补。
            for name in ("summary.final_summary", "summary.if_next"):
                if name not in clear:
                    clear.append(name)
            previous_summary = slot_text(last_flat, "summary.final_summary")
            if previous_summary:
                host_note = (
                    host_note
                    + "\n上一轮面向用户的正文：\n"
                    + previous_summary
                    + "\n同一问题的补充，把本轮新事实补进这段正文。本窗口若是另一个问题，第一段只回答本窗口这句，上一轮仍然成立的事实不超过两句。个人槽里的旧化验留在画像里。本轮 clear 里没有的治疗槽，不要把治疗正文新增进答案。"
                )
            _trace_line(tracer, "# 追问前清空总结\nsummary.final_summary、summary.if_next")
        base = empty_chain(agent=agent_cfg)
        _overlay_flat(
            base, flat_portrait(page, "current"),
            PORTRAIT_FACT_GROUPS + ("drug_mention",), clear=set(),
        )
        locked = set() if mention.get("current_echo") else drug_names
        _overlay_flat(
            base, last_flat, ("mechanism", "diagnosis", "clinical", "summary"),
            clear=set(clear) | locked,
        )
        if locked:
            _blank_slots(base, locked)
        from tools.agent.thought_chain.graph import _recompute_gaps

        base = _recompute_gaps(base, agent_cfg)
        stage("retrieval", "start")
        anchor = ""
        if patient:
            anchor = str((patient.get("current") or {}).get("diagnosis_anchor") or "")
        search = opening_query(
            chain_query, flat_portrait(page, "current"), anchor=anchor, repo=repo,
        )
        detected = plan_tables(
            search, "medical", patient=patient or {}, repo=repo, attach_anchor=False,
        )
        collections = union_collections(
            detected, list(page.get("hint_collections") or []), repo=repo,
        )
        medical = run_thought_chain(
            query=chain_query, intent="medical", chain_id="medical", patient=patient or {},
            snapshot=base, search_query=search, host_note=host_note, prompt_kind=prompt_kind,
            skip_drug=not drug_on, fill_mode=fill_mode,
            plan_collections=collections,
            repo=repo, complete_fn=complete_fn, tracer=tracer,
            disclose=True, recall_bucket=list(page.get("recall") or []),
            reasoning_effort=reasoning_effort, enable_thinking=enable_thinking,
            chain=True,
        )
        from tools.agent.session.ledger import log_chain_turns

        log_chain_turns(page, dialog_id, medical.get("turns"))
        page["hint_collections"] = list(collections)
        _write_flat(page, medical["portrait"], stamp, groups=("mechanism", "diagnosis", "clinical", "summary"))
        if not mention.get("current_echo"):
            for dotted in drug_slot_names(agent_cfg):
                write_state(page, dotted, text="none", evidence_ids=[], stamp=stamp)
        elif not drug_on:
            for dotted in drug_slot_names(agent_cfg):
                copy_last_into_current(page, dotted, stamp)
        else:
            for dotted in order:
                if dotted in drug_names:
                    continue
                if dotted not in clear:
                    copy_last_into_current(page, dotted, stamp)
        # 入桶日志不随主题快照回滚，先核对本轮正文。
        missing = _bad_close(page, dialog_id, agent_cfg)
        if missing:
            raise ThoughtChainError("收口校验未通过: " + ",".join(missing))
        disclosed = medical.get("disclose") or {}
        opening = disclosed.get("turn_opening") or disclosed.get("opening_recall") or {}
        appended = disclosed.get("appended_recall") or {}
        page["opening_recall"] = opening
        page["appended_recall"] = appended
        added = seal_recall(page, opening, appended, stamp)
        from tools.agent.session.ledger import append_recall

        for row in added:
            append_recall(page, dialog_id, row)
        # 开场召回结束时图里已经切到 analysis。这里才结束，覆盖整个模型循环。
        stage("analysis", "done")
        portrait = flat_portrait(page, "current")
    except (ThoughtChainError, ProviderError, GraphRecursionError) as exc:
        restore_theme(page, snap)
        if isinstance(exc, ProviderError):
            raise
        from tools.agent.session.ledger import write_chain_log

        write_chain_log(page, dialog_id, "", str(exc), "")
        record = _log(session, dialog_id, chain_query, host, agent_log, log_dir)
        return _pack(
            session, status="failed", intent=None, followup={},
            projected="", messages=[], review=None, record=record, run_chain=False,
            mode="turn", prior_query=_prior_query(session, dialog_id),
            raw={"error": str(exc)}, harness=None,
        )
    except Exception:
        restore_theme(page, snap)
        raise
    session["pending_replies"] = []
    projected = ""
    record = _log(session, dialog_id, chain_query, host, agent_log, log_dir)
    return _pack(
        session, status="filled", intent=None, followup={},
        projected=projected, messages=[], review=review, record=record, run_chain=True,
        mode="turn", prior_query=_prior_query(session, dialog_id),
        raw={"portrait": portrait_out.get("turns"), "medical": medical.get("turns")},
        harness={"rewrite": clear, "self_review": medical.get("self_review") or {}}, portrait=portrait,
    )


def _default_complete(messages, **kwargs):
    from tools.runtime.llm import complete
    return complete(messages, **kwargs)


def _group_text(flat: dict[str, Any], groups: tuple[str, ...]) -> bool:
    for group in groups:
        for val in (flat.get(group) or {}).values():
            if isinstance(val, dict) and str(val.get("text") or "").strip():
                return True
    return False


def _prior_personal_note(flat: dict[str, Any], query: str, repo: Path | None) -> str:
    """本轮原话和上一轮个人画像。待填槽仍是空的，模型按步决定保留或改写。"""
    from tools.agent.session.review import fact_slot_names

    spoken = str(query or "").strip() or "（空）"
    lines = [f"本轮原话：{spoken}", "上一轮已采用的个人画像"]
    for dotted in fact_slot_names(repo=repo):
        text = slot_text(flat, dotted).strip()
        lines.append(f"{dotted}: {text or '（空）'}")
    return "\n".join(lines)


def _overlay_flat(snapshot: dict[str, Any], flat: dict[str, Any], groups: tuple[str, ...], *, clear: set[str]) -> None:
    for group in groups:
        block = snapshot.setdefault(group, {})
        for key, val in (flat.get(group) or {}).items():
            dotted = f"{group}.{key}"
            if dotted in clear:
                block[key] = None
                continue
            if isinstance(val, dict) and str(val.get("text") or "").strip():
                block[key] = {"text": val.get("text") or "", "evidence_ids": list(val.get("evidence_ids") or [])}


def _blank_slots(snapshot: dict[str, Any], names: set[str]) -> None:
    for dotted in names:
        group, _, key = dotted.partition(".")
        if group in snapshot and key in snapshot[group]:
            snapshot[group][key] = None


def _write_flat(page: dict[str, Any], portrait: dict[str, Any], stamp: dict[str, Any], *, groups: tuple[str, ...]) -> None:
    for dotted in list(page["slots"]):
        group, _, key = dotted.partition(".")
        if group not in groups:
            continue
        val = ((portrait or {}).get(group) or {}).get(key)
        if not isinstance(val, dict):
            continue
        text = str(val.get("text") or "").strip()
        if not text:
            continue
        if is_keep(text):
            copy_last_into_current(page, dotted, stamp)
            continue
        last_text = str(((page["slots"][dotted].get("last") or {}).get("text") or "")).strip()
        if text == "未提供" and last_text and last_text != "未提供":
            text = last_text
        write_state(
            page, dotted, text=text,
            evidence_ids=list(val.get("evidence_ids") or []), stamp=stamp,
        )


def _bad_close(page: dict[str, Any], dialog_id: int, agent: dict[str, Any]) -> list[str]:
    """各槽须有本轮正文，最终总结不能用宿主跳过句交差。"""
    missing: list[str] = []
    for dotted, slot in page["slots"].items():
        current = slot.get("current") or {}
        text = str(current.get("text") or "").strip()
        stamp = current.get("session_dialog_id") or {}
        skipped_summary = dotted == "summary.final_summary" and is_host_skip(text, agent)
        if not text or skipped_summary or int(stamp.get("dialog_id") or 0) != int(dialog_id):
            missing.append(dotted)
    return missing


def _empty_currents(page: dict[str, Any]) -> list[str]:
    missing: list[str] = []
    for dotted, slot in page["slots"].items():
        text = str((slot.get("current") or {}).get("text") or "").strip()
        if not text:
            missing.append(dotted)
    return missing


def _books(rows: list[dict[str, Any]] | None) -> dict[str, list[dict[str, Any]]]:
    """召回桶条目按书名收回，给 ChainTrace.recall 打篇数。"""
    books: dict[str, list[dict[str, Any]]] = {}
    for row in rows or []:
        book = str(row.get("book") or "bucket")
        books.setdefault(book, []).append(
            {
                "text_id": row.get("text_id") or "",
                "content": row.get("content") or "",
                "hang": {"chain": []},
            }
        )
    return books
