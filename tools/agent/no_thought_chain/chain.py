"""关链直答。

会话仍持有对话、召回桶、全量画像三态和固定个体槽。
先快照并只轮转个人五组，跑画像链回填这五组，再做一次路由、召回、作答，把本轮召回收入桶。
医学四组不轮转、不写入。
"""
from __future__ import annotations

import re
from contextlib import closing
from pathlib import Path
from typing import Any, Callable

from tools.retrieval.timing import measure
from tools.agent.session.errors import SessionError
from tools.agent.session.log import append_session_log
from tools.agent.session.theme import (
    dialog_stamp,
    flat_portrait,
    restore_theme,
    rotate_theme,
    seal_recall,
    snapshot_theme,
)
from tools.agent.thought_chain.config import (
    ThoughtChainError,
    apply_loop_overrides,
    load_agent,
    loop_bool,
    loop_effort,
    loop_int,
    loop_lang,
    loop_thinking_budget,
)
from tools.agent.thought_chain.loop import ROOT, parse_direct_answer
from tools.agent.thought_chain.patient import slots_to_patient
from tools.agent.thought_chain.prompt import answer_lang_rule, t
from tools.agent.thought_chain.recall import dumps_recall, history_notice


def _personal_groups() -> tuple[str, ...]:
    """画像链回填的组。医学四组不在这里。"""
    from tools.agent.session.review import PORTRAIT_FACT_GROUPS

    return PORTRAIT_FACT_GROUPS + ("drug_mention",)


def _personal_gap(page: dict[str, Any], dialog_id: int, groups: tuple[str, ...]) -> list[str]:
    """个人槽 current 没正文，或戳不是本轮。"""
    missing: list[str] = []
    allowed = set(groups)
    for dotted, slot in page["slots"].items():
        if dotted.partition(".")[0] not in allowed:
            continue
        current = slot.get("current") or {}
        text = str(current.get("text") or "").strip()
        stamp = current.get("session_dialog_id") or {}
        if not text or int(stamp.get("dialog_id") or 0) != int(dialog_id):
            missing.append(dotted)
    return missing


def _refresh_personal(
    session: dict[str, Any],
    *,
    query: str,
    patient: dict[str, Any],
    dialog_id: int,
    stamp: dict[str, Any],
    repo: Path | None,
    complete_fn: Callable[..., str] | None,
    tracer,
    reasoning_effort: str | None,
    enable_thinking: bool | None,
) -> None:
    """与跑链相同的画像链，只轮转并回填个人五组。"""
    from tools.agent.session.chain_fill import _prior_personal_note, _write_flat
    from tools.agent.thought_chain.loop import run_thought_chain
    from tools.route.chain import empty_chain

    from tools.agent.session.progress import stage

    groups = _personal_groups()
    rotate_theme(session, groups)
    stage("portrait", "start")
    agent_cfg = load_agent(repo=repo)
    portrait_out = run_thought_chain(
        query=query,
        intent="medical",
        chain_id="portrait",
        patient=patient,
        snapshot=empty_chain(agent=agent_cfg),
        host_note=_prior_personal_note(flat_portrait(session, "last"), query, repo),
        repo=repo,
        complete_fn=complete_fn,
        tracer=tracer,
        reasoning_effort=reasoning_effort,
        enable_thinking=enable_thinking,
        chain=True,
    )
    from tools.agent.session.ledger import log_chain_turns

    log_chain_turns(session, dialog_id, portrait_out.get("turns"))
    stage("portrait", "done")
    _write_flat(session, portrait_out["portrait"], stamp, groups=groups)
    missing = _personal_gap(session, dialog_id, groups)
    if missing:
        raise SessionError("个人画像没收齐: " + ",".join(missing))


def execute_direct(
    *,
    patient: dict[str, Any] | None = None,
    answer_lang: str = "zh",
    repo: Path | None = None,
    complete_fn: Callable[..., str] | None = None,
    tracer=None,
    session: dict[str, Any] | None = None,
    log_dir: Path | None = None,
    reasoning_effort: str | None = None,
    enable_thinking: bool | None = None,
) -> dict[str, Any]:
    """用会话窗口里的原文做关链直答。先刷新个人画像，再召回。"""
    from tools.agent.session.errors import SessionError as _WindowError
    from tools.agent.session.result import _window_query

    if session is None:
        raise _WindowError("会话窗口是空的")
    pending = [str(item).strip() for item in (session.get("pending_replies") or []) if str(item).strip()]
    if not pending:
        raise _WindowError("会话窗口是空的")
    chain_query = _window_query(pending, pending[-1])
    dialog_id = int(session["queries"][-1]["dialog_id"])
    stamp = dialog_stamp(session["session_id"], dialog_id)
    snap = snapshot_theme(session)
    try:
        _refresh_personal(
            session,
            query=chain_query,
            patient=patient or {},
            dialog_id=dialog_id,
            stamp=stamp,
            repo=repo,
            complete_fn=complete_fn,
            tracer=tracer,
            reasoning_effort=reasoning_effort,
            enable_thinking=enable_thinking,
        )
        from tools.agent.session.progress import stage

        stage("retrieval", "start")
        answer, fresh_recall, collections = _answer(
            session,
            query=chain_query,
            patient=patient or {},
            repo=repo,
            complete_fn=complete_fn,
            tracer=tracer,
            reasoning_effort=reasoning_effort,
            enable_thinking=enable_thinking,
            answer_lang=answer_lang,
        )
        added = seal_recall(session, fresh_recall, {}, stamp)
        from tools.agent.session.ledger import append_recall

        for row in added:
            append_recall(session, dialog_id, row)
        session["opening_recall"] = fresh_recall
        session["appended_recall"] = {}
        session["hint_collections"] = list(collections)
        _store_answer(session, dialog_id, answer)
        session["pending_replies"] = []
    except (ThoughtChainError, SessionError) as exc:
        restore_theme(session, snap)
        from tools.agent.session.ledger import write_chain_log

        write_chain_log(session, dialog_id, "", str(exc), "")
        record = _log(session, dialog_id, chain_query, log_dir)
        return _pack(
            session, status="failed", projected="", record=record, raw={"error": str(exc)},
        )
    except Exception:
        restore_theme(session, snap)
        raise
    record = _log(session, dialog_id, chain_query, log_dir, collections=collections)
    return _pack(
        session, status="filled", projected="", record=record,
        raw={"answer": answer},
    )


def _answer(
    session: dict[str, Any],
    *,
    query: str,
    patient: dict[str, Any],
    repo: Path | None,
    complete_fn: Callable[..., str] | None,
    tracer,
    reasoning_effort: str | None,
    enable_thinking: bool | None,
    answer_lang: str,
) -> tuple[str, dict[str, list[dict[str, Any]]], list[str]]:
    """路由、开场召回、折叠后一次作答。不写画像。"""
    from tools.agent.session import retrieval_history
    from tools.agent.session.diagnostics import ExecutorCall
    from tools.agent.session.kit import opening_incoming, opening_query, plan_tables, union_collections
    from tools.agent.session.progress import stage
    from tools.agent.session.theme import new_recall_records, opening_with_bucket
    from tools.agent.session.user_view import recall_count_of
    from tools.agent.thought_chain.tools import RetrievalSession
    from tools.runtime.llm import complete

    agent = load_agent(repo=repo)
    apply_loop_overrides(
        agent,
        chain=False,
        reasoning_effort=reasoning_effort,
        enable_thinking=enable_thinking,
        answer_lang=answer_lang,
    )
    lang = loop_lang(agent)
    anchor = str((patient.get("current") or {}).get("diagnosis_anchor") or "").strip()
    search = opening_query(query, flat_portrait(session, "current"), anchor=anchor, repo=repo)
    detected = plan_tables(search, "medical", patient=patient, repo=repo, attach_anchor=False)
    collections = union_collections(detected, list(session.get("hint_collections") or []), repo=repo)
    _line(tracer, "# 关链直答")
    _line(tracer, "# 路由 " + ("、".join(collections) if collections else "（无表）"))
    with closing(RetrievalSession(
        repo or ROOT,
        observation_hits=loop_int(agent, "observation_hits"),
        observation_hit_chars=loop_int(agent, "observation_hit_chars"),
    )) as retrieval:
        incoming = opening_incoming(search, collections, session=retrieval, repo=repo)
        incoming.extend(_label_incoming(query, patient, session=retrieval, agent=agent,
                                        repo=repo, tracer=tracer))
    fresh = _books(incoming)
    folded = opening_with_bucket(session, fresh)
    if tracer is not None and hasattr(tracer, "opening"):
        n_hits = sum(len(rows or []) for rows in fresh.values())
        tracer.opening(n_hits, collections)
    if tracer is not None and hasattr(tracer, "recall"):
        tracer.excerpt_books = loop_int(agent, "trace_excerpt_books")
        tracer.excerpt_hits = loop_int(agent, "trace_excerpt_hits")
        tracer.excerpt_chars = loop_int(agent, "trace_excerpt_chars")
        tracer.recall("开场", fresh)
    descriptors = ""
    if patient:
        _bound, descriptors, _keys = slots_to_patient(
            patient, query=search, repo=repo, lang=lang,
        )
    # 把未核实的旧行与本轮可用材料分开发送。
    current, history = {}, {}
    for book, rows in folded.items():
        for row in rows:
            target = history if row.get("history_only") is True else current
            target.setdefault(book, []).append(row)
    messages = _messages(
        lang=lang,
        dialog=_dialog_text(session),
        recall=dumps_recall(current),
        history=dumps_recall(history) if history else "",
        history_note=history_notice(lang, history),
        portrait=_portrait_text(flat_portrait(session, "current")),
        descriptors=descriptors.strip() or "（未载入）",
    )
    call = complete_fn or complete
    kwargs = _llm_kwargs(agent, tracer, repo=repo)
    dialog_id = session["queries"][-1]["dialog_id"]
    pending = (tid for _, tid, _ in new_recall_records(session, fresh, {}))
    stage("retrieval", "done", recall_count_of(session, dialog_id, pending_ids=pending))
    stage("draft", "start")
    try:
        with measure("answer"):
            record = ExecutorCall("direct")
            retrieval_history.model_input(record, folded)
            raw = record.invoke(call, messages, **kwargs)
    finally:
        stage("draft", "done")
    # 首存的说明书历史行只保留 text_id。仅核对本次实际送入的编号。
    label_ids = {
        str(row.get("set_id") or row["text_id"]).strip().lower()
        for book, rows in folded.items() if book.startswith("L2-SPL-")
        for row in rows
    }
    answer = record.parse(parse_direct_answer, raw, lang=lang, label_ids=label_ids)
    if tracer is not None and hasattr(tracer, "finish"):
        tracer.finish(answer)
    return answer, fresh, collections


def _messages(
    *,
    lang: str,
    dialog: str,
    recall: str,
    portrait: str,
    descriptors: str,
    history: str = "",
    history_note: str = "",
) -> list[dict[str, str]]:
    """一次请求。只有存在历史行时才分区，模型不再查工具。"""
    system = t(lang, "direct_system") + answer_lang_rule(lang) + t(lang, "direct_json")
    material = [{"role": "user", "content": "召回:\n" + recall}]
    if history:
        material = [
            {"role": "user", "content": t(lang, "direct_history") + history},
            {"role": "user", "content": t(lang, "direct_current") + recall},
        ]
    return [
        {"role": "system", "content": system},
        {"role": "user", "content": "对话:\n" + dialog},
        *material,
        {"role": "user", "content": "个体画像:\n" + portrait},
        {"role": "user", "content": "固定个体槽:\n" + descriptors},
        {"role": "user", "content": t(lang, "turn_prefix") + t(lang, "direct_guide") + history_note},
    ]


_LABEL_NAME = re.compile(
    r"(?<![\w-])([a-z]{4,})(?=\s+label\b)|\blabel\s+for\s+([a-z]{4,})(?=\s*(?:[.,;:!?，。；：！？]|$))",
    re.IGNORECASE | re.ASCII,
)


def _label_key(gloss, name: str) -> str:
    """只处理整词，沿用 align_drug_name 的主表优先和英译规范化。"""
    english = gloss.primary.get(name) or gloss.open.get(name) or ""
    alias = " ".join(english.split()).strip("-")
    return (alias if len(alias) >= 2 else name).casefold()


def _label_rows(session, key: str):
    # 没有定位索引时 candidates 返回整表，不能只判断非空。
    for row in session.drugs().candidates("alias", key):
        if any(str(k).strip().casefold() == key for k in row.get("entity_keys") or []):
            yield row


def _single_ingredient(session, key: str) -> bool:
    """只补查同名且可能被原工具选中的版本均是该单一成分的英文名。"""
    from tools.agent.thought_chain.tools import _name_matches

    exact = False
    for row in _label_rows(session, key):
        name = str(row.get("drug_name") or "").casefold()
        if not _name_matches(name, key):
            continue
        ingredients = row.get("active_ingredients") or []
        if len(ingredients) != 1 or not isinstance(ingredients[0], dict):
            return False
        if str(ingredients[0].get("name") or "").strip().casefold() != key:
            return False
        exact |= name == key
    return exact


@measure("_label_incoming")
def _label_incoming(
    query: str,
    patient: dict[str, Any],
    *,
    session,
    agent: dict,
    repo: Path | None,
    tracer=None,
) -> list[tuple[str, dict[str, Any], bool]]:
    """关链在调用模型前，把当前用药和问句里点到的药的说明书放进召回。"""
    from tools.agent.session import retrieval_history
    from tools.agent.session.review import med_line_name
    from tools.agent.thought_chain.recall import records_from_result
    from tools.agent.thought_chain.tools import fetch_label_resolved
    from tools.retrieval.config import safety_section_types

    root = repo or ROOT
    names: list[str] = []
    meds = str(((patient or {}).get("current") or {}).get("recent_meds") or "")
    for part in meds.replace(";", "；").split("；"):
        line = part.strip()
        if line:
            names.append(med_line_name(line))
    gloss = session.glossaries
    requested = dict.fromkeys((m[1] or m[2]).casefold() for m in _LABEL_NAME.finditer(query))
    matched = (word for table in (gloss.primary, gloss.open) for word in table
               if len(word) >= 3 and word in query)
    for word in dict.fromkeys(matched):
        if word in names:
            continue
        if any(_label_rows(session, _label_key(gloss, word))):
            names.append(word)
    for name in names:
        requested.pop(_label_key(gloss, name), None)
    names.extend(key for key in requested if _single_ingredient(session, key))
    out: list[tuple[str, dict[str, Any], bool]] = []
    types = safety_section_types(session.rag)
    for name in names:
        with retrieval_history.search("tool", "fetch_safety", {"set_id": name}) as trace:
            result = fetch_label_resolved(name, session=session, repo=root)
            rows = records_from_result(
                "fetch_safety",
                result,
                hit_chars=loop_int(agent, "observation_hit_chars"),
                safety_section_chars=loop_int(agent, "evidence_safety_section_chars"),
                section_types=types,
            )
            if trace:
                trace.result(result, _books(rows))
        if rows:
            out.extend(rows)
            for _cid, rec, _skip in rows:
                sid = str((rec or {}).get("set_id") or "").strip()
                if sid:
                    _line(tracer, f"# 说明书入召回：{name}、set_id={sid}")
            continue
        err = "未形成召回行"
        if isinstance(result, dict):
            err = str(result.get("error") or err).split("\n", 1)[0].strip() or err
        _line(tracer, f"# 说明书未入召回：{name}、{err}")
    return out


def _books(incoming: list[tuple[str, dict[str, Any], bool]]) -> dict[str, list[dict[str, Any]]]:
    """opening_incoming 的三元组收成按书名分组的召回。"""
    books: dict[str, list[dict[str, Any]]] = {}
    for cid, rec, _skip in incoming:
        if not isinstance(rec, dict):
            continue
        books.setdefault(str(cid), []).append(rec)
    return books


def _dialog_text(session: dict[str, Any]) -> str:
    """本会话对话。关链写过的回答留在同一条上。"""
    lines: list[str] = []
    for row in session.get("queries") or []:
        text = str(row.get("text") or "").strip()
        answer = str(row.get("answer") or "").strip()
        if text:
            lines.append(f"用户：{text}")
        if answer:
            lines.append(f"回答：{answer}")
    return "\n".join(lines) if lines else "（无）"


def _portrait_text(flat: dict[str, Any]) -> str:
    """单态 current。空槽不送。"""
    lines: list[str] = []
    for group, slots in (flat or {}).items():
        if not isinstance(slots, dict):
            continue
        for key, val in slots.items():
            if not isinstance(val, dict):
                continue
            text = str(val.get("text") or "").strip()
            if not text:
                continue
            ids = [str(item) for item in (val.get("evidence_ids") or []) if str(item).strip()]
            line = f"{group}.{key}: {text}"
            if ids:
                line += " evidence_ids=" + ",".join(ids)
            lines.append(line)
    return "\n".join(lines) if lines else "（当前态无正文）"


def _store_answer(session: dict[str, Any], dialog_id: int, answer: str) -> None:
    for row in reversed(session.get("queries") or []):
        if int(row.get("dialog_id") or 0) == int(dialog_id):
            row["answer"] = answer
            return
    raise SessionError("本轮对话不在会话里")


def _llm_kwargs(agent: dict[str, Any], tracer, *, repo: Path | None) -> dict[str, Any]:
    kwargs: dict[str, Any] = {
        "output_schema": {"type": "object"},
        "repo": repo,
        "enable_thinking": loop_bool(agent, "enable_thinking"),
        "reasoning_effort": loop_effort(agent),
        "thinking_budget": loop_thinking_budget(agent),
        "timeout": loop_int(agent, "llm_timeout_sec"),
        # 关链直答的一次作答。不是画像链，也不是分析链，规格未改槽。
        "slot": "llm_for_thought_chain",
    }
    if tracer is not None and hasattr(tracer, "delta"):
        kwargs["on_delta"] = tracer.delta
    return kwargs


def _line(tracer, text: str) -> None:
    if tracer is not None and hasattr(tracer, "line"):
        tracer.line(text)


def _log(session, dialog_id, query, log_dir, collections: list[str] | None = None) -> dict[str, Any]:
    record = {
        "session_id": session["session_id"],
        "dialog_id": dialog_id,
        "query": query,
        "chain": "direct",
        "collections": list(collections or []),
    }
    if log_dir is not None:
        append_session_log(session["session_id"], record, log_dir=log_dir)
    return record


def _pack(session, *, status, projected, record, raw) -> dict[str, Any]:
    portrait = flat_portrait(session, "current")
    return {
        "status": status,
        "pending_replies": list(session["pending_replies"]),
        "portrait_intent": "",
        "followup": {},
        "portrait": portrait,
        "previous_echo": list(session["queries"]),
        "opening_recall": session.get("opening_recall") or {},
        "appended_recall": session.get("appended_recall") or {},
        "projected": projected,
        "recall_bucket": list(session.get("recall") or []),
        "hint_collections": list(session.get("hint_collections") or []),
        "slot_ledger": session["slots"],
        "session": session,
        "session_id": session["session_id"],
        "dialog_id": int(session["queries"][-1]["dialog_id"]) if session.get("queries") else 0,
        "log_record": record,
        "model_raw": raw,
        "harness": {"self_review": {"adopted": [], "skipped": []}} if status == "filled" else None,
        "rethink_pre_review": None,
    }
