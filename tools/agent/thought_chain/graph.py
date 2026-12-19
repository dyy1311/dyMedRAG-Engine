"""LangGraph 编排思考链。模型仍出 JSON 动作，不走厂商 tool_calls。"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Callable, Literal, TypedDict

import yaml
from langgraph.graph import END, START, StateGraph

from tools.agent.session import retrieval_history
from tools.agent.session.diagnostics import ExecutorCall
from tools.agent.thought_chain.config import (
    ThoughtChainError,
    apply_loop_overrides,
    load_agent,
    load_patient_schema,
    loop_bool,
    loop_confidence,
    loop_int,
    loop_lang,
    loop_thinking_budget,
)
from tools.agent.thought_chain.i18n import t
from tools.agent.thought_chain.loop import (
    ROOT,
    apply_patch,
    apply_revision_rows,
    chain_complete,
    check_revisions,
    parse_action,
    review_patch_only,
    slots_valid,
    visible_evidence_ids,
)
from tools.agent.thought_chain.disclose import build_disclose
from tools.agent.thought_chain.recall import (
    RETRIEVE_TOOLS,
    hits_to_recall,
    merge_records,
    records_from_result,
    tool_observation,
)
from tools.agent.thought_chain.patient import (
    empty_patient,
    load_patient_source,
    slots_to_patient,
)
from tools.agent.thought_chain.prompt import (
    build_messages,
    current_and_next,
    apply_opening_prefills,
    detect_slot_intent,
    trim_mechanism_fills,
    drug_involved,
    is_host_skip,
    drug_slot_names,
    host_prefill_text,
    required_gaps,
    required_names,
    revision_targets,
    resolve_search_recommend,
    skip_step_patch,
    slot_empty,
    slot_text,
    slot_value,
    turn_cap_fills,
    turn_cap_text,
)
from tools.agent.session.review import query_drug_names, repair_drug_slots
from tools.agent.thought_chain.tools import RetrievalSession, execute_tool
from tools.agent.thought_chain.trace import ChainTrace
from tools.retrieval.config import load_rag, safety_section_types, terms_paths
from tools.retrieval.terms import load_glossaries
from tools.route.chain import empty_chain
from tools.route.detect import detect_disease_keys_aligned, detect_hit_subjects
from tools.route.probe import bundle_collections, existing_tables
from tools.route.route import route
from tools.runtime import llm
from tools.wiki.hang import attach_hangs, wiki_hang_config

SUMMARY_KEYS = ("self_review", "disease_principle", "judgment", "final_summary")


class ChainState(TypedDict, total=False):
    query: str
    intent: str
    chain: str
    descriptors: str
    patient: dict[str, Any]
    snapshot: dict[str, Any]
    observation: str
    opening_recall: dict[str, list[dict[str, Any]]]
    appended_recall: dict[str, list[dict[str, Any]]]
    plan_collections: list[str]
    turns: list[dict[str, Any]]
    action: dict[str, Any]
    turn_index: int
    done: bool
    step_id: str
    summary: str
    drug_active: bool
    drug_step_index: int
    finish_rejects: int
    finish_reject_step: str
    step_rounds: int
    step_rounds_id: str
    disclosed: dict[str, list[str]]
    opening_ready: bool
    host_note: str
    search_query: str
    prompt_kind: str
    drug_on: bool
    skip_drug: bool
    recall_bucket: list[dict[str, Any]]
    visible_recall: dict[str, list[dict[str, Any]]]
    turn_opening: dict[str, list[dict[str, Any]]]
    fill_mode: str
    one_slot: bool
    safety_gave_up: bool
    summary_overlap: bool
    self_review_log: dict[str, Any]
    quote_fails: int


class ChainContext:
    """图节点闭包：会话、配置、LLM、进度。不进 LangGraph state。"""

    def __init__(
        self,
        *,
        repo: Path,
        agent: dict[str, Any],
        session: RetrievalSession,
        own_session: bool,
        complete_fn: Callable[..., str],
        tracer: ChainTrace,
        limit: int,
        observation_hits: int,
        observation_hit_chars: int,
        tool_chars: int,
        evidence_cap: int,
        evidence_safety_cap: int,
        evidence_safety_section_chars: int,
        step_cap: int,
        timeout: int | None,
        inject_llm_kwargs: bool,
        schema: dict[str, Any],
        spectra: list[str],
        existing: set[str],
        slot_intent: str,
        each_max_step: int,
    ) -> None:
        self.repo = repo
        self.agent = agent
        self.session = session
        self.own_session = own_session
        self.complete_fn = complete_fn
        self.tracer = tracer
        self.limit = limit
        self.observation_hits = observation_hits
        self.observation_hit_chars = observation_hit_chars
        self.tool_chars = tool_chars
        self.evidence_cap = evidence_cap
        self.evidence_safety_cap = evidence_safety_cap
        self.evidence_safety_section_chars = evidence_safety_section_chars
        self.step_cap = step_cap
        self.timeout = timeout
        self.inject_llm_kwargs = inject_llm_kwargs
        self.schema = schema
        self.spectra = spectra
        self.existing = existing
        self.slot_intent = slot_intent
        self.each_max_step = each_max_step


def _chain_slot(ctx: ChainContext) -> str:
    """画像链和分析链分槽。复写判断不走这里。"""
    chain_id = str(getattr(ctx, "chain_id", "") or "")
    if chain_id == "portrait":
        return "llm_portrait_chain"
    if chain_id == "medical":
        return "llm_analysis_chain"
    return "llm_for_thought_chain"


def _call_llm(ctx: ChainContext, messages: list[dict[str, str]], record: ExecutorCall) -> str:
    """画像链走 llm_portrait_chain，分析链走 llm_analysis_chain。"""
    kwargs: dict[str, Any] = {
        "output_schema": {"type": "object"},
        "repo": ctx.repo,
    }
    if ctx.inject_llm_kwargs:
        kwargs["enable_thinking"] = bool(ctx.agent["loop"]["enable_thinking"])
        effort = str(ctx.agent["loop"]["reasoning_effort"]).strip()
        if effort:
            kwargs["reasoning_effort"] = effort
        kwargs["thinking_budget"] = loop_thinking_budget(ctx.agent)
        kwargs["on_delta"] = ctx.tracer.delta
        if ctx.timeout is not None:
            kwargs["timeout"] = ctx.timeout
        kwargs["slot"] = _chain_slot(ctx)
    return record.invoke(ctx.complete_fn, messages, **kwargs)


def _count_hits(hits: dict[str, list[dict]]) -> int:
    return sum(len(v or []) for v in hits.values())


def _filled_keys(before: dict[str, Any], after: dict[str, Any]) -> list[str]:
    old = set(before.get("gaps") or [])
    new = set(after.get("gaps") or [])
    return sorted(old - new)


def _finding_left_blank(query: str, snapshot: dict[str, Any]) -> str:
    """原话里有检查数字时，findings 不能继续写未提供。"""
    marks = ("CTA", "CT", "检查", "提示", "狭窄", "超声", "mmol", "血糖")
    if not any(ch.isdigit() for ch in query):
        return ""
    if not any(mark.lower() in query.lower() for mark in marks):
        return ""
    text = slot_text(snapshot, "investigation_view.findings")
    if text in {"", "未提供"}:
        return "本轮原话里的检查结果要写入 investigation_view.findings，不能留成未提供"
    return ""


def _invented_personal(
    before: dict[str, Any],
    after: dict[str, Any],
    query: str,
    patient: dict[str, Any],
) -> str:
    """档案和原话都没有的评分、夜间症状，拒绝写入个人槽。"""
    source = query + json.dumps(patient, ensure_ascii=False)
    banned = ("mMRC", "CAT", "夜间憋醒")
    for group in ("presentation", "treatment", "investigation_view", "history_view"):
        old = before.get(group) or {}
        new = after.get(group) or {}
        if not isinstance(new, dict):
            continue
        for key, val in new.items():
            text = str((val or {}).get("text") or "") if isinstance(val, dict) else ""
            old_text = str((old.get(key) or {}).get("text") or "") if isinstance(old.get(key), dict) else ""
            fresh = text[len(old_text):] if text.startswith(old_text) else text
            for word in banned:
                if word in fresh and word not in source:
                    return f"档案和本轮原话都没有「{word}」，不能写进个人槽"
    return ""


def _locked_skip_change(before: dict[str, Any], patch: dict[str, Any], agent: dict[str, Any]) -> str:
    """宿主跳过句不能被改成别的正文。"""
    for group, payload in (patch or {}).items():
        if not isinstance(payload, dict):
            continue
        for key, val in payload.items():
            if not isinstance(val, dict):
                continue
            proposed = str(val.get("text") or "").strip()
            current = slot_text(before, f"{group}.{key}")
            if proposed and is_host_skip(current, agent) and proposed != current:
                return f"{group}.{key} 该槽由宿主锁定"
    return ""


def _dose_after_missing(snapshot: dict[str, Any], dotted: str) -> str:
    text = slot_text(snapshot, dotted)
    idx = text.find("未检索到")
    if idx < 0:
        return ""
    window = text[idx : idx + 400]
    if "mg" in window.lower() or "毫克" in window:
        return "未检索到之后不能接剂量"
    for mark in ("每日", "一天"):
        pos = window.find(mark)
        if pos >= 0 and any(ch.isdigit() for ch in window[pos : pos + 8]):
            return "未检索到之后不能接剂量"
    return ""


def _recompute_gaps(snapshot: dict[str, Any], agent: dict[str, Any]) -> dict[str, Any]:
    out = {k: dict(v) if isinstance(v, dict) else v for k, v in snapshot.items() if k != "gaps"}
    gaps = []
    for group, keys in agent["portrait"]["groups"].items():
        for key in keys:
            if (out.get(group) or {}).get(key) is None:
                gaps.append(f"{group}.{key}")
    out["gaps"] = gaps
    return out


def _null_summary(snapshot: dict[str, Any], agent: dict[str, Any]) -> dict[str, Any]:
    """再评估只清空汇总四槽，保留机制链与诊断。"""
    out = {k: dict(v) if isinstance(v, dict) else v for k, v in snapshot.items() if k != "gaps"}
    group = dict(out.get("summary") or {})
    for key in SUMMARY_KEYS:
        group[str(key)] = None
    out["summary"] = group
    return _recompute_gaps(out, agent)


def _rounds(state: ChainState, step_id: str) -> int:
    if str(state.get("step_rounds_id") or "") != step_id:
        return 0
    return int(state.get("step_rounds") or 0)


def _round_bump(state: ChainState, step_id: str) -> dict[str, Any]:
    return {"step_rounds": _rounds(state, step_id) + 1, "step_rounds_id": step_id}


def _turn_rec(
    state: ChainState,
    rec: dict[str, Any],
    *,
    step_id: str | None = None,
) -> dict[str, Any]:
    """turns 条目带当前步骤 id，便于对照 trace。"""
    sid = str(step_id if step_id is not None else state.get("step_id") or "")
    return {**rec, "step_id": sid}


def _drug_on(state: ChainState) -> bool:
    return bool(state.get("drug_on"))


def _grain(state: ChainState) -> dict[str, Any]:
    return {
        "fill_mode": str(state.get("fill_mode") or "comprehensive"),
        "one_slot": bool(state.get("one_slot")),
    }


def _req(ctx: ChainContext, state: ChainState) -> list[str]:
    return required_names(
        ctx.agent,
        str(state.get("chain") or ""),
        state.get("snapshot") or {},
        drug_on=_drug_on(state),
        **_grain(state),
    )


def _pointer(ctx: ChainContext, state: ChainState):
    return current_and_next(
        ctx.agent["thinking_guide"],
        state["chain"],
        state.get("snapshot") or {},
        drug_active=bool(state.get("drug_active")),
        drug_step_index=int(state.get("drug_step_index") or 0),
        required=_req(ctx, state),
        turn_cap=turn_cap_text(ctx.agent),
        drug_on=_drug_on(state),
        **_grain(state),
    )


def _can_stop(ctx: ChainContext, state: ChainState, *, index: int) -> bool:
    if index > ctx.step_cap:
        return True
    snapshot = state.get("snapshot") or {}
    chain_id = str(state.get("chain") or "")
    required = _req(ctx, state)
    valid = not required_gaps(snapshot, required) and slots_valid(
        snapshot, agent=ctx.agent, required=required
    )
    if turn_cap_fills(
        ctx.agent["thinking_guide"], chain_id, snapshot, turn_cap_text(ctx.agent)
    ):
        # 保留上限句供审查。医学链已无可填步骤时，不能再要求模型继续填写。
        return chain_id == "medical" and valid and _pointer(ctx, state)[0] is None
    if valid:
        return True
    return chain_complete(
        agent=ctx.agent,
        chain=chain_id,
        snapshot=snapshot,
        drug_on=_drug_on(state),
        **_grain(state),
    )


def _opening_retrieve(
    ctx: ChainContext,
    query: str,
    collections: list[str],
) -> tuple[dict[str, list[dict]], dict[str, list[dict[str, Any]]]]:
    """开场 N4 + hang。填链与直答共用。返回命中与冻结的开场召回。"""
    with retrieval_history.search("opening", "retrieve", {"query": query, "collections": collections}) as trace:
        hits = ctx.session.hybrid(query, collections)
        hang_mode, hang_divisor = wiki_hang_config(ctx.repo)
        if hang_mode == "mandatory":
            hits = attach_hangs(
                hits,
                hang_mode=hang_mode,
                hang_divisor=hang_divisor,
                repo=ctx.repo,
            )
        recall = hits_to_recall(hits, ctx.observation_hits, ctx.observation_hit_chars)
        if trace:
            trace.result(hits, recall)
    return hits, recall


def _recalled_set_ids(state: ChainState) -> set[str]:
    """本轮已经进召回的说明书。同一 set_id 再查一次仍算这一条。"""
    from tools.retrieval.l2 import is_set_id

    found: set[str] = set()
    for bucket in (
        state.get("appended_recall"),
        state.get("visible_recall"),
        state.get("opening_recall"),
    ):
        for rows in (bucket or {}).values():
            for rec in rows or []:
                if not isinstance(rec, dict):
                    continue
                for key in ("set_id", "text_id"):
                    val = str(rec.get(key) or "").strip()
                    if val and is_set_id(val):
                        found.add(val)
    return found


def _label_drug_key(rec: dict[str, Any]) -> str:
    """同一种药的归并键。重名只看药名，版本先后仍是同一味。"""
    chain = ((rec.get("hang") or {}).get("chain") or [])
    title = ""
    if chain and isinstance(chain[0], dict):
        title = str(chain[0].get("unit_title") or "").strip()
    return title.casefold()


def _owned_label_groups(state: ChainState) -> dict[str, set[str]]:
    """本轮召回里实际落下的说明书。一味药一组，组内是它的 set_id。"""
    from tools.retrieval.l2 import is_set_id

    groups: dict[str, set[str]] = {}
    for bucket in (
        state.get("appended_recall"),
        state.get("visible_recall"),
        state.get("opening_recall"),
    ):
        for rows in (bucket or {}).values():
            for rec in rows or []:
                if not isinstance(rec, dict) or rec.get("history_only") is True:
                    continue
                sid = str(rec.get("set_id") or rec.get("text_id") or "").strip()
                if not sid or not is_set_id(sid):
                    continue
                key = _label_drug_key(rec) or sid
                groups.setdefault(key, set()).add(sid)
    return groups


def _filled_set_ids(snapshot: dict[str, Any]) -> set[str]:
    """模型写进药物槽的说明书编号。同一条只算一次。"""
    from tools.retrieval.l2 import is_set_id

    found: set[str] = set()
    for dotted in ("clinical.drug_info", "clinical.drug_guide"):
        val = slot_value(snapshot, dotted)
        ids = val.get("evidence_ids") if isinstance(val, dict) else []
        for item in ids or []:
            text = str(item or "").strip()
            if is_set_id(text):
                found.add(text)
    return found


def _labels_chosen(groups: dict[str, set[str]], filled: set[str]) -> bool:
    """每种已查到的药，模型选中的 set_id 都在该药的编号里，且没有多选、没有选到别的药。"""
    owned: set[str] = set()
    for ids in groups.values():
        owned |= ids
    if not filled <= owned:
        return False
    if len(filled) != len(groups):
        return False
    return all(bool(filled & ids) for ids in groups.values())


def _safety_mismatch(ctx: ChainContext, state: ChainState) -> tuple[int, int] | None:
    """已查到说明书的药，模型还没选中对应 set_id 时，返回 (已选种数, 已查到种数)。

    查询没有落下 set_id 的药不要求再补。同一种药的重名和不同版本只算一种。
    """
    if state.get("safety_gave_up") or not _drug_on(state):
        return None
    snapshot = state.get("snapshot") or {}
    names = drug_slot_names(ctx.agent)
    if any(slot_empty(snapshot, name) for name in names):
        return None
    groups = _owned_label_groups(state)
    filled = _filled_set_ids(snapshot)
    if _labels_chosen(groups, filled):
        return None
    return len(filled & set().union(*groups.values())) if groups else 0, len(groups)


def _user_analysis_stage(state: ChainState) -> None:
    """开场召回已经结束。医学链接下来是模型循环，用户页改显示深度分析。"""
    if state.get("chain") != "medical":
        return
    from tools.agent.session.progress import stage

    stage("retrieval", "done")
    stage("analysis", "start")


def _medical_opening(lang: str, spectra: list[str]) -> str:
    names = ("、" if lang == "zh" else ", ").join(spectra)
    status = t(lang, "spectrum_hit", names=names) if names else t(lang, "spectrum_miss")
    return t(lang, "opening_ready") + "\n" + status + t(lang, "spectrum_scope")


def _open_node(ctx: ChainContext, state: ChainState) -> dict[str, Any]:
    lang = loop_lang(ctx.agent)
    note = str(state.get("host_note") or "").strip()
    if state.get("opening_ready"):
        opening_recall = dict(state.get("opening_recall") or {})
        if state.get("chain") == "portrait":
            observation = t(lang, "portrait_no_retrieve")
        else:
            n = sum(len(v or []) for v in opening_recall.values())
            if hasattr(ctx.tracer, "opening"):
                ctx.tracer.opening(n, list(state["plan_collections"]))
            if hasattr(ctx.tracer, "recall"):
                ctx.tracer.recall("开场", opening_recall)
            observation = _medical_opening(lang, ctx.spectra)
        if note:
            observation = note + "\n" + observation
        ctx.tracer.turn_event(observation)
        _user_analysis_stage(state)
        return {
            "observation": observation,
            "opening_recall": opening_recall,
            "appended_recall": dict(state.get("appended_recall") or {}),
            "turn_index": 0,
            "turns": [],
            "done": False,
            "snapshot": state.get("snapshot") or {},
            "drug_active": False,
            "drug_step_index": 0,
            "finish_rejects": 0,
            "finish_reject_step": "",
            "step_rounds": 0,
            "step_rounds_id": "",
            "disclosed": {},
        }
    hits, opening_recall = _opening_retrieve(
        ctx,
        str(state.get("search_query") or state["query"]),
        list(state["plan_collections"] or []),
    )
    if hasattr(ctx.tracer, "opening"):
        ctx.tracer.opening(_count_hits(hits), list(state["plan_collections"]))
    fresh = opening_recall
    bucket = list(state.get("recall_bucket") or [])
    if bucket:
        from tools.agent.session.theme import opening_with_bucket

        folded = opening_with_bucket({"recall": bucket}, fresh)
        seen = {str(row.get("text_id") or "") for row in bucket}
        new_n = 0
        for rows in fresh.values():
            for rec in rows or []:
                text_id = str(rec.get("text_id") or "")
                if text_id and text_id not in seen:
                    new_n += 1
        folded_n = sum(len(rows or []) for rows in folded.values())
        ctx.tracer.line(f"# 召回桶 {len(bucket)}条；本轮开场新 {new_n}条；折叠后可见 {folded_n}条")
        visible = folded
    else:
        visible = fresh
    ctx.tracer.recall("本轮开场", fresh)
    before = state.get("snapshot") or {}
    snapshot, opened, applied = apply_opening_prefills(
        before,
        ctx.agent,
        spectra=ctx.spectra,
        slot_intent=ctx.slot_intent,
        query=str(state.get("query") or ""),
    )
    for prefill_id in applied:
        ctx.tracer.line(f"# 宿主预填 {prefill_id}")
    if opened:
        ctx.tracer.patch(opened, len(snapshot.get("gaps") or []), snapshot=snapshot)
    from tools.agent.session.progress import fill_rows, note_fills

    opened_fills = fill_rows(list(opened or []), snapshot)
    note_fills(opened_fills)
    observation = _medical_opening(lang, ctx.spectra)
    if note:
        observation = note + "\n" + observation
    ctx.tracer.turn_event(observation)
    _user_analysis_stage(state)
    return {
        "observation": observation,
        "opening_recall": fresh,
        "turn_opening": fresh,
        "visible_recall": visible,
        "appended_recall": {},
        "turn_index": 0,
        "turns": (
            [_turn_rec(state, {"action": "patch", "filled": list(opened or []), "fills": opened_fills})]
            if opened_fills
            else []
        ),
        "done": False,
        "snapshot": snapshot,
        "drug_active": False,
        "drug_step_index": 0,
        "finish_rejects": 0,
        "finish_reject_step": "",
        "step_rounds": 0,
        "step_rounds_id": "",
        "disclosed": {},
    }


def _model_node(ctx: ChainContext, state: ChainState) -> dict[str, Any]:
    if state.get("done"):
        return {"done": True}
    mismatch = _safety_mismatch(ctx, state)
    if mismatch is not None:
        got, need = mismatch
        snapshot = dict(state.get("snapshot") or {})
        lang = loop_lang(ctx.agent)
        if _rounds(state, "why") >= ctx.each_max_step:
            current, _ = _pointer(ctx, state)
            patch = skip_step_patch(
                current, snapshot, text=host_prefill_text(ctx.agent, "step_turn_cap")
            )
            ctx.tracer.line("# 说明书仍缺，why 已达单步上限，不再补查")
            return {
                "action": {"action": "patch", "portrait_patch": patch},
                "observation": t(lang, "step_cap_obs", step_id="why"),
                "safety_gave_up": True,
                "step_rounds": 0,
                "step_rounds_id": "",
                "done": False,
            }
        clinical = dict(snapshot.get("clinical") or {})
        clinical["drug_guide"] = None
        snapshot["clinical"] = clinical
        return {
            "snapshot": snapshot,
            "observation": t(lang, "safety_count_obs", got=got, need=need),
            "action": {"action": "need_more"},
            "done": False,
            **_round_bump(state, "why"),
        }
    snapshot = state.get("snapshot") or {}
    qstate = state["chain"]
    prior = int(state.get("turn_index") or 0)
    if prior > 0 and _can_stop(ctx, state, index=prior):
        return {
            "done": True,
            "action": {"action": "finish"},
            "summary": slot_text(snapshot, "summary.final_summary"),
            "turn_index": prior,
        }
    index = prior + 1
    if index > ctx.step_cap:
        ctx.tracer.line(f"# 达到 max_step={ctx.step_cap}")
        return {
            "done": True,
            "action": {"action": "finish"},
            "summary": slot_text(snapshot, "summary.final_summary"),
            "turn_index": index,
        }
    current, _ = _pointer(ctx, state)
    step_id = str((current or {}).get("id") or "done")
    if _rounds(state, step_id) >= ctx.each_max_step:
        if qstate == "portrait":
            raise ThoughtChainError("个人画像单步次数用尽")
        patch = skip_step_patch(
            current, snapshot, text=host_prefill_text(ctx.agent, "step_turn_cap")
        )
        if patch:
            ctx.tracer.line(f"# 单步超过 {ctx.each_max_step} 轮，跳过 {step_id}")
            gave_up = {"safety_gave_up": True} if step_id == "why" else {}
            return {
                "action": {"action": "patch", "portrait_patch": patch},
                "observation": t(
                    loop_lang(ctx.agent), "step_cap_obs", step_id=step_id
                ),
                "turn_index": index,
                "step_id": step_id,
                "step_rounds": 0,
                "step_rounds_id": "",
                "done": False,
                **gave_up,
            }
    observation = state.get("observation") or ""
    ctx.tracer.turn(index, step_id, qstate)
    messages = build_messages(
        query=state["query"],
        chain_id=qstate,
        descriptors=state.get("descriptors") or "",
        snapshot=snapshot,
        observation=observation,
        repo=ctx.repo,
        collection_enum=getattr(ctx.session, "collection_enum", None),
        drug_active=bool(state.get("drug_active")),
        drug_step_index=int(state.get("drug_step_index") or 0),
        spectra=ctx.spectra,
        existing_tables=sorted(ctx.existing),
        agent=ctx.agent,
        opening_recall=state.get("visible_recall") or state.get("opening_recall") or {},
        appended_recall=state.get("appended_recall") or {},
        drug_on=_drug_on(state),
        prompt_kind=str(state.get("prompt_kind") or "full"),
        host_note=str(state.get("host_note") or ""),
        fill_mode=str(state.get("fill_mode") or "comprehensive"),
        one_slot=bool(state.get("one_slot")),
        overlap=bool(state.get("summary_overlap")),
    )
    record = ExecutorCall(ctx.chain_id if ctx.chain_id in ("portrait", "medical") else "chain")
    evidence = None
    if qstate == "medical":
        evidence = retrieval_history.model_input(
            record, state.get("visible_recall") or state.get("opening_recall"), state.get("appended_recall")
        )
    raw = _call_llm(ctx, messages, record)
    try:
        action = record.parse(parse_action, raw, lang=loop_lang(ctx.agent), step_id=step_id, agent=ctx.agent)
        retrieval_history.declarations(evidence, action)
    except ThoughtChainError as exc:
        ctx.tracer.line(f"# 动作无效 {exc}")
        turns = list(state.get("turns") or [])
        turns.append(
            _turn_rec(
                state,
                {"action": "action_error", "error": str(exc)},
                step_id=step_id,
            )
        )
        fails = int(state.get("quote_fails") or 0)
        json_fail_limit = loop_int(ctx.agent, "json_fail_limit")
        if "Expecting" in str(exc):
            fails += 1
            if fails >= json_fail_limit and qstate != "portrait":
                current, _ = _pointer(ctx, state)
                patch = skip_step_patch(
                    current, snapshot, text=host_prefill_text(ctx.agent, "step_turn_cap")
                )
                if patch:
                    ctx.tracer.line(
                        f"# JSON 连续 {json_fail_limit} 次无效，跳过 {step_id}"
                    )
                    return {
                        "action": {"action": "patch", "portrait_patch": patch},
                        "observation": t(loop_lang(ctx.agent), "step_cap_obs", step_id=step_id),
                        "turn_index": index,
                        "step_id": step_id,
                        "quote_fails": 0,
                        "turns": turns,
                        "done": False,
                    }
        return {
            "action": {"action": "need_more"},
            "observation": t(loop_lang(ctx.agent), "action_invalid", exc=exc),
            "turn_index": index,
            "step_id": step_id,
            "quote_fails": fails,
            "turns": turns,
            "done": False,
            **_round_bump(state, step_id),
        }
    if action.get("action") == "finish":
        if _can_stop(ctx, state, index=index):
            return {
                "action": action,
                "turn_index": index,
                "step_id": step_id,
                "summary": slot_text(snapshot, "summary.final_summary"),
                "observation": observation,
                "done": True,
            }
        stored_step = str(state.get("finish_reject_step") or "")
        rejects = 0 if stored_step != step_id else int(state.get("finish_rejects") or 0)
        rejects += 1
        if rejects > 2:
            if qstate == "portrait":
                raise ThoughtChainError("个人画像单步次数用尽")
            current, _ = _pointer(ctx, state)
            patch = skip_step_patch(
                current, snapshot, text=host_prefill_text(ctx.agent, "finish_skip")
            )
            if patch:
                ctx.tracer.line(f"# 提前 finish 超过 2 次，跳过 {step_id}")
                return {
                    "action": {"action": "patch", "portrait_patch": patch},
                    "observation": t(
                        loop_lang(ctx.agent), "finish_skip_obs", step_id=step_id
                    ),
                    "turn_index": index,
                    "step_id": step_id,
                    "finish_rejects": 0,
                    "finish_reject_step": "",
                    "done": False,
                }
        return {
            "action": {"action": "need_more"},
            "observation": t(loop_lang(ctx.agent), "not_ready_finish"),
            "turn_index": index,
            "step_id": step_id,
            "finish_rejects": rejects,
            "finish_reject_step": step_id,
            "done": False,
            **_round_bump(state, step_id),
        }
    bumped = {} if action.get("action") == "patch" else _round_bump(state, step_id)
    return {
        "action": action,
        "turn_index": index,
        "step_id": step_id,
        "observation": observation,
        "done": False,
        **bumped,
    }


def _disclose_key(args: dict[str, Any]) -> str:
    """同一父节点只披露一次。unit_id 优先；否则书号+层。"""
    uid = str(args.get("unit_id") or "").strip()
    if uid:
        return uid
    corpus = str(args.get("corpus_id") or "").strip()
    level = args.get("level")
    if corpus and level is not None:
        return f"{corpus}#level={level}"
    return ""


def _disclose_child_ids(result: Any) -> list[str]:
    rows = result if isinstance(result, list) else []
    out: list[str] = []
    for row in rows:
        if not isinstance(row, dict):
            continue
        uid = str(row.get("unit_id") or "").strip()
        if uid:
            out.append(uid)
    return out


def _disclose_note(lang: str, key: str, children: list[str], *, repeated: bool) -> str:
    child_text = "、".join(children) if children else t(lang, "disclose_no_child")
    name = "disclose_dup" if repeated else "disclose_next"
    return t(lang, name, parent=key or t(lang, "empty"), children=child_text)


def _tool_observation(
    lang: str,
    name: str,
    result: Any,
    added: int,
    delta: dict[str, list[dict[str, Any]]],
    tool_chars: int,
) -> str:
    """兼容现有 graph 调用与测试，实际规则由共享召回模块维护。"""
    return tool_observation(lang, name, result, added, delta, tool_chars)


def _without_matched_history(
    opening: dict[str, list[dict[str, Any]]],
    keys: set[tuple[str, str]],
) -> dict[str, list[dict[str, Any]]]:
    """仅移除同篇同号的历史投影，保留本轮开场和其它历史行。"""
    visible = {}
    for book, rows in opening.items():
        kept = [
            r for r in rows
            if r.get("history_only") is not True or (book, r["text_id"]) not in keys
        ]
        if kept:
            visible[book] = kept
    return visible


def _tool_node(ctx: ChainContext, state: ChainState) -> dict[str, Any]:
    action = state["action"]
    name = str(action["name"])
    args = dict(action.get("args") or {})
    lang = loop_lang(ctx.agent)
    if state.get("chain") == "portrait":
        observation = "个人画像链不能调用工具。" if lang == "zh" else "The personal portrait chain cannot call tools."
        ctx.tracer.line("# 拒绝工具")
        turns = list(state.get("turns") or [])
        turns.append(_turn_rec(state, {"action": "tool_rejected", "name": name}))
        return {
            "observation": observation,
            "turns": turns,
            "done": False,
            **_round_bump(state, str(state.get("step_id") or "")),
        }
    if name in RETRIEVE_TOOLS and not args.get("collections"):
        current, _ = _pointer(ctx, state)
        rec = resolve_search_recommend(
            list((current or {}).get("search_recommend") or []),
            spectra=ctx.spectra,
            existing=ctx.existing,
        )
        if rec:
            args["collections"] = rec
    ctx.tracer.tool(name, args)
    disclosed = dict(state.get("disclosed") or {})
    if name == "wiki_disclose":
        key = _disclose_key(args)
        if key and key in disclosed:
            observation = _disclose_note(
                lang, key, disclosed[key], repeated=True
            )
            ctx.tracer.turn_event(observation)
            turns = list(state.get("turns") or [])
            turns.append(_turn_rec(state, {"action": "tool", "name": name}))
            return {
                "observation": observation,
                "turns": turns,
                "done": False,
            }
    with retrieval_history.search("tool", name, args) as trace:
        if name == "fetch_safety":
            from tools.agent.thought_chain.tools import fetch_label_resolved

            result = fetch_label_resolved(
                str(args.get("set_id") or ""), session=ctx.session, repo=ctx.repo
            )
        else:
            result = execute_tool(name, args, session=ctx.session, repo=ctx.repo)
        incoming = records_from_result(
            name,
            result,
            hit_chars=ctx.observation_hit_chars,
            safety_section_chars=ctx.evidence_safety_section_chars,
            section_types=safety_section_types(ctx.session.rag),
        )
        appended = dict(state.get("appended_recall") or {})
        visible = state.get("visible_recall") or state.get("opening_recall") or {}
        added = 0
        delta: dict[str, list[dict[str, Any]]] = {}
        if incoming:
            # 先允许本轮结果参与去重。只有通过同叶等检查的记录才替换历史行。
            candidates = {(book, rec["text_id"]) for book, rec, _ in incoming}
            appended, added, delta = merge_records(
                _without_matched_history(visible, candidates),
                appended,
                incoming,
            )
            if added:
                retained = {(book, rec["text_id"]) for book, rows in delta.items() for rec in rows}
                visible = _without_matched_history(visible, retained)
                ctx.tracer.recall("追加", delta)
        if trace:
            trace.result(result, delta)
    observation = _tool_observation(
        lang, name, result, added, delta, ctx.tool_chars
    )
    if isinstance(result, dict) and result.get("host_pick"):
        observation = str(result["host_pick"]) + "\n" + observation
    extra: dict[str, Any] = {}
    if name == "wiki_disclose" and not (
        isinstance(result, dict) and result.get("error")
    ):
        key = _disclose_key(args)
        children = _disclose_child_ids(result)
        if key:
            disclosed[key] = children
            extra["disclosed"] = disclosed
        observation = observation + "\n" + _disclose_note(
            lang, key, children, repeated=False
        )
    ctx.tracer.turn_event(observation)
    turns = list(state.get("turns") or [])
    turns.append(_turn_rec(state, {"action": "tool", "name": name}))
    return {
        "observation": observation,
        "visible_recall": visible,
        "appended_recall": appended,
        "turns": turns,
        "done": False,
        **extra,
    }


def _proposed(snapshot: dict[str, Any], patch: dict[str, Any], dotted: str) -> str:
    group, _, key = dotted.partition(".")
    raw = ((patch or {}).get(group) or {}).get(key)
    if isinstance(raw, dict) and str(raw.get("text") or "").strip():
        return str(raw.get("text") or "").strip()
    return slot_text(snapshot, dotted)


def _patch_self_review(ctx: ChainContext, state: ChainState) -> dict[str, Any]:
    """校验整份 revisions。不合格则单态不变。"""
    lang = loop_lang(ctx.agent)
    turns = list(state.get("turns") or [])
    action = state.get("action") or {}
    conclusion = review_patch_only(action.get("portrait_patch"))
    allowed = revision_targets(ctx.agent, state.get("snapshot") or {}, drug_on=_drug_on(state))
    visible = visible_evidence_ids(
        state.get("visible_recall"), state.get("appended_recall")
    )
    rows, detail = check_revisions(
        action.get("revisions"),
        allowed=allowed,
        visible=visible,
        agent=ctx.agent,
    )
    if not conclusion:
        detail = detail or "portrait_patch 只能写 summary.self_review 的审查结论"
    if detail or rows is None:
        fails = int(state.get("review_format_fails") or 0) + 1
        turns.append(_turn_rec(state, {"action": "patch_error", "error": detail}))
        if fails >= 2:
            snapshot = dict(state.get("snapshot") or {})
            summary = dict(snapshot.get("summary") or {})
            summary["self_review"] = {
                "text": "修订格式两次不合格，本步不改旧槽",
                "evidence_ids": [],
            }
            snapshot["summary"] = summary
            snapshot = _recompute_gaps(snapshot, ctx.agent)
            ctx.tracer.line("# 自我审查格式失败两次，进入下一步")
            return {
                "snapshot": snapshot,
                "observation": "修订格式两次不合格，本步不改旧槽",
                "turns": turns,
                "review_format_fails": 0,
                "done": False,
                "step_rounds": 0,
                "step_rounds_id": "",
            }
        example = t(lang, "self_review_rule", allowed="mechanism.symptoms")
        return {
            "observation": t(lang, "revision_reject", detail=detail or "格式不合格") + "\n" + example,
            "turns": turns,
            "review_format_fails": fails,
            "done": False,
            **_round_bump(state, "self_review"),
        }
    threshold = loop_confidence(ctx.agent)
    snapshot, adopted, skipped = apply_revision_rows(
        state["snapshot"], rows, threshold=threshold
    )
    group = dict(snapshot.get("summary") or {})
    group["self_review"] = {"text": conclusion, "evidence_ids": []}
    snapshot["summary"] = group
    gaps = []
    for name, keys in ctx.agent["portrait"]["groups"].items():
        block = snapshot.get(name) or {}
        for key in keys:
            val = block.get(key)
            text = str((val or {}).get("text") or "").strip() if isinstance(val, dict) else ""
            if not text:
                gaps.append(f"{name}.{key}")
    snapshot["gaps"] = gaps
    log = {
        "adopted": [{"slot": row["slot"], "text": row["text"]} for row in adopted],
        "skipped": [{"slot": row["slot"], "confidence": row["confidence"]} for row in skipped],
    }
    turns.append(_turn_rec(state, {"action": "patch", "self_review": log}))
    return {
        "snapshot": snapshot,
        "observation": t(lang, "merged"),
        "turns": turns,
        "self_review_log": log,
        "done": False,
        "step_rounds": 0,
        "step_rounds_id": "",
        "finish_rejects": 0,
        "finish_reject_step": "",
    }


def _patch_node(ctx: ChainContext, state: ChainState) -> dict[str, Any]:
    if str(state.get("step_id") or "") == "self_review":
        return _patch_self_review(ctx, state)
    before = state["snapshot"]
    turns = list(state.get("turns") or [])
    qstate = state["chain"]
    drug_active = bool(state.get("drug_active"))
    drug_index = int(state.get("drug_step_index") or 0)
    lang = loop_lang(ctx.agent)
    patch = state["action"]["portrait_patch"]
    final_text = _proposed(before, patch, "summary.final_summary")
    invite = _proposed(before, patch, "summary.if_next")
    if invite and invite in final_text:
        turns.append(_turn_rec(state, {"action": "patch_error", "error": "if_next 重叠"}))
        return {
            "observation": "summary.final_summary 含有 summary.if_next 的正文，请先改写总结，不要由宿主删句。",
            "turns": turns,
            "summary_overlap": True,
            "done": False,
            **_round_bump(state, str(state.get("step_id") or "")),
        }
    visible = None
    if qstate == "medical":
        visible = visible_evidence_ids(state.get("visible_recall"), state.get("appended_recall"))
    try:
        snapshot = apply_patch(
            before,
            patch,
            agent=ctx.agent,
            chain_id=qstate,
            drug_on=_drug_on(state),
            overlap=bool(state.get("summary_overlap")),
            visible=visible,
            **_grain(state),
        )
        reported = state["action"].get("gaps")
        if reported is not None:
            host_gaps = list(snapshot.get("gaps") or [])
            if not isinstance(reported, list) or {str(x) for x in reported} != set(host_gaps):
                raise ThoughtChainError(t(lang, "err_gaps"))
    except ThoughtChainError as exc:
        ctx.tracer.line(f"# 填写失败 {exc}")
        turns.append(_turn_rec(state, {"action": "patch_error", "error": str(exc)}))
        return {
            "observation": t(loop_lang(ctx.agent), "patch_fail", exc=exc),
            "turns": turns,
            "done": False,
            **_round_bump(state, str(state.get("step_id") or "")),
        }
    if qstate == "portrait":
        for group, payload in list(snapshot.items()):
            if not isinstance(payload, dict):
                continue
            for key, val in list(payload.items()):
                if isinstance(val, dict) and "evidence_ids" in val:
                    val["evidence_ids"] = []
                    payload[key] = val
            snapshot[group] = payload
        query = str(state.get("query") or "")
        meds = str(((state.get("patient") or {}).get("current") or {}).get("recent_meds") or "")
        review = slot_text(snapshot, "treatment.drug_review")
        mention = slot_text(snapshot, "drug_mention.names")
        if is_host_skip(review, ctx.agent):
            review = "keep"
        if is_host_skip(mention, ctx.agent):
            mention = "keep"
        settled = repair_drug_slots(
            meds,
            review,
            mention,
            query,
            query_drug_names(query, ctx.session.glossaries, ctx.session.drugs()),
        )
        lang = loop_lang(ctx.agent)
        missed = t(lang, "drug_review_miss", names=settled["missed"]) if settled["missed"] else ""
        step_id = str(state.get("step_id") or "")
        if missed and _rounds(state, step_id) < 1:
            turns.append(_turn_rec(state, {"action": "patch_error", "error": "新开药未写成一行"}))
            ctx.tracer.line("# 填写失败 " + missed)
            return {
                "observation": missed,
                "turns": turns,
                "done": False,
                **_round_bump(state, step_id),
            }
        if missed:
            ctx.tracer.line("# 宿主修复 " + missed)
        snapshot["treatment"]["drug_review"] = {"text": settled["review"], "evidence_ids": []}
        snapshot["drug_mention"]["names"] = {"text": settled["mention"], "evidence_ids": []}
        finding_gap = _finding_left_blank(query, snapshot)
        if finding_gap:
            turns.append(_turn_rec(state, {"action": "patch_error", "error": finding_gap}))
            ctx.tracer.line("# 填写失败 " + finding_gap)
            return {
                "observation": finding_gap,
                "turns": turns,
                "done": False,
                **_round_bump(state, str(state.get("step_id") or "")),
            }
        invented = _invented_personal(before, snapshot, str(state.get("query") or ""), state.get("patient") or {})
        if invented:
            turns.append(_turn_rec(state, {"action": "patch_error", "error": invented}))
            ctx.tracer.line("# 填写失败 " + invented)
            return {
                "observation": invented,
                "turns": turns,
                "done": False,
                **_round_bump(state, str(state.get("step_id") or "")),
            }
    locked = _locked_skip_change(before, patch, ctx.agent)
    if locked:
        turns.append(_turn_rec(state, {"action": "patch_error", "error": locked}))
        return {
            "observation": locked,
            "turns": turns,
            "done": False,
            **_round_bump(state, str(state.get("step_id") or "")),
        }
    dose_ban = _dose_after_missing(snapshot, "summary.final_summary")
    if dose_ban:
        turns.append(_turn_rec(state, {"action": "patch_error", "error": dose_ban}))
        return {
            "observation": dose_ban,
            "turns": turns,
            "done": False,
            **_round_bump(state, str(state.get("step_id") or "")),
        }
    filled = _filled_keys(before, snapshot)
    ctx.tracer.patch(filled, len(snapshot.get("gaps") or []), snapshot=snapshot)
    from tools.agent.session.progress import fill_rows, note_fills

    filled_rows = fill_rows(filled, snapshot)
    note_fills(filled_rows)
    turns.append(
        _turn_rec(
            state,
            {
                "action": "patch",
                "gaps": list(snapshot.get("gaps") or []),
                "filled": filled,
                "fills": filled_rows,
            },
        )
    )

    observation = t(loop_lang(ctx.agent), "merged")
    appended = dict(state.get("appended_recall") or {})

    # 本步写出新正文才清零。只把槽改回空不算推进。
    checked = dict(state)
    checked["snapshot"] = snapshot
    if filled and _safety_mismatch(ctx, checked) is None:
        rounds = {"step_rounds": 0, "step_rounds_id": ""}
    else:
        rounds = _round_bump(state, str(state.get("step_id") or ""))
    return {
        "snapshot": snapshot,
        "observation": observation,
        "appended_recall": appended,
        "turns": turns,
        "drug_active": drug_active,
        "drug_step_index": drug_index,
        "finish_rejects": 0,
        "finish_reject_step": "",
        "done": False,
        **rounds,
    }


def _finish_node(ctx: ChainContext, state: ChainState) -> dict[str, Any]:
    summary = slot_text(state.get("snapshot") or {}, "summary.final_summary")
    if not summary:
        summary = str(state.get("summary") or "").strip()
    ctx.tracer.finish(summary or None)
    turns = list(state.get("turns") or [])
    rec: dict[str, Any] = _turn_rec(state, {"action": "finish"})
    if summary:
        rec["summary"] = summary
    if not turns or turns[-1].get("action") != "finish":
        turns.append(rec)
    return {"turns": turns, "done": True, "summary": summary or None}


def _route_action(state: ChainState) -> Literal["tool", "patch", "finish", "model"]:
    action = (state.get("action") or {}).get("action")
    if action == "tool":
        return "tool"
    if action == "patch":
        return "patch"
    if action == "need_more":
        return "model"
    return "finish"


def build_graph(ctx: ChainContext):
    g = StateGraph(ChainState)
    g.add_node("open", lambda s: _open_node(ctx, s))
    g.add_node("model", lambda s: _model_node(ctx, s))
    g.add_node("tool", lambda s: _tool_node(ctx, s))
    g.add_node("patch", lambda s: _patch_node(ctx, s))
    g.add_node("finish", lambda s: _finish_node(ctx, s))
    g.add_edge(START, "open")
    g.add_edge("open", "model")
    g.add_conditional_edges(
        "model",
        _route_action,
        {
            "tool": "tool",
            "patch": "patch",
            "finish": "finish",
            "model": "model",
        },
    )
    g.add_edge("tool", "model")
    g.add_edge("patch", "model")
    g.add_edge("finish", END)
    return g.compile()


def run_graph(
    *,
    query: str,
    intent: str,
    chain_id: str = "medical",
    patient_path: Path | None = None,
    patient: dict[str, Any] | None = None,
    snapshot: dict[str, Any] | None = None,
    opening_recall: dict[str, list[dict[str, Any]]] | None = None,
    appended_recall: dict[str, list[dict[str, Any]]] | None = None,
    recall_bucket: list[dict[str, Any]] | None = None,
    host_note: str = "",
    skip_drug: bool = False,
    search_query: str = "",
    plan_collections: list[str] | None = None,
    prompt_kind: str = "full",
    fill_mode: str = "comprehensive",
    repo: Path | None = None,
    complete_fn: Callable[..., str] | None = None,
    max_step: int | None = None,
    session: RetrievalSession | None = None,
    tracer: ChainTrace | None = None,
    disclose: bool = False,
    chain: bool | None = None,
    reasoning_effort: str | None = None,
    enable_thinking: bool | None = None,
    answer_lang: str | None = None,
) -> dict[str, Any]:
    repo = repo or ROOT
    if intent not in {"medical", "non_medical"}:
        raise ThoughtChainError("--intent 必须是 medical|non_medical")
    agent = load_agent(repo=repo)
    apply_loop_overrides(
        agent,
        chain=chain,
        chain_id=chain_id,
        reasoning_effort=reasoning_effort,
        enable_thinking=enable_thinking,
        answer_lang=answer_lang,
    )
    chain_on = loop_bool(agent, "chain")
    if intent == "non_medical":
        out: dict[str, Any] = {
            "intent": intent,
            "chain": False,
            "portrait": None,
            "turns": [],
            "summary": None,
        }
        if disclose:
            out["disclose"] = build_disclose(
                query=query,
                intent=intent,
                chain_id=chain_id,
                patient={},
                descriptors="",
                snapshot=None,
                opening_recall={},
                appended_recall={},
            )
        return out
    if not chain_on:
        raise ThoughtChainError("思考图只做填链。关链直答使用会话工具 execute。")
    if patient is not None and patient_path is not None:
        raise ThoughtChainError("patient 与 patient_path 只能给一个")
    if chain_id not in {"portrait", "medical"}:
        raise ThoughtChainError("chain_id 必须是 portrait|medical")
    caller_anchored = patient is not None or patient_path is not None
    schema = load_patient_schema(repo=repo)
    lang = loop_lang(agent)
    if patient is not None:
        patient, descriptors, disease_from_patient = slots_to_patient(
            patient,
            query=query,
            repo=repo,
            lang=lang,
        )
    elif patient is None and patient_path is None:
        patient = empty_patient(schema=schema)
        descriptors = ""
        disease_from_patient = []
    else:
        patient, descriptors, disease_from_patient = load_patient_source(
            "file", patient_path, query=query, repo=repo, lang=lang
        )

    rag = load_rag(repo)
    corpus = yaml.safe_load((repo / "corpus_config.yaml").read_text(encoding="utf-8"))
    cfg = bundle_collections(rag, corpus)
    existing = set(existing_tables(repo, rag))
    aliases = rag.get("route_hit_aliases") or {}
    disease_aliases = rag["route_disease_aliases"]
    gloss = load_glossaries(terms_paths(repo, rag))
    if fill_mode not in {"comprehensive", "detailed"}:
        raise ThoughtChainError("fill_mode 必须是 comprehensive|detailed")
    one_slot = chain_id == "medical" and fill_mode == "detailed"
    if caller_anchored:
        disease_keys = list(disease_from_patient)
    else:
        disease_keys = detect_disease_keys_aligned(query, disease_aliases, gloss)
    hit_subjects = detect_hit_subjects(query, aliases)
    plan = route(
        intent,
        disease_keys=disease_keys,
        hit_subjects=hit_subjects,
        drug_keys=[],
        collections_cfg=cfg,
        existing_tables=existing,
    )
    opening_names = list(plan.collections)
    if plan_collections is not None:
        opening_names = list(plan_collections)
        spectrum_text = search_query or query
        disease_keys = detect_disease_keys_aligned(spectrum_text, disease_aliases, gloss)
    snapshot = snapshot if snapshot is not None else empty_chain(agent=agent)
    limit = loop_int(agent, "observation_chars")
    observation_hits = loop_int(agent, "observation_hits")
    observation_hit_chars = loop_int(agent, "observation_hit_chars")
    tool_chars = loop_int(agent, "tool_chars")
    evidence_cap = loop_int(agent, "evidence_cap")
    evidence_safety_cap = loop_int(agent, "evidence_safety_cap")
    evidence_safety_section_chars = loop_int(agent, "evidence_safety_section_chars")
    step_cap = int(max_step) if max_step is not None else loop_int(agent, "max_step")
    each_max_step = loop_int(agent, "each_max_step")
    timeout = loop_int(agent, "llm_timeout_sec")
    inject = complete_fn is None
    complete_fn = complete_fn or llm.complete
    own_session = session is None
    session = session or RetrievalSession(
        repo,
        observation_hits=observation_hits,
        observation_hit_chars=observation_hit_chars,
    )
    session.default_collections = list(opening_names)
    slot_intent = detect_slot_intent(query, agent["slot_intent"])
    trim_mechanism_fills(agent, query, slot_intent)
    ctx = ChainContext(
        repo=repo,
        agent=agent,
        session=session,
        own_session=own_session,
        complete_fn=complete_fn,
        tracer=tracer or ChainTrace(None),
        limit=limit,
        observation_hits=observation_hits,
        observation_hit_chars=observation_hit_chars,
        tool_chars=tool_chars,
        evidence_cap=evidence_cap,
        evidence_safety_cap=evidence_safety_cap,
        evidence_safety_section_chars=evidence_safety_section_chars,
        step_cap=step_cap,
        timeout=timeout,
        inject_llm_kwargs=inject,
        schema=schema,
        spectra=list(disease_keys),
        existing=existing,
        slot_intent=slot_intent,
        each_max_step=each_max_step,
    )
    ctx.chain_id = chain_id
    ctx.tracer.excerpt_books = loop_int(agent, "trace_excerpt_books")
    ctx.tracer.excerpt_hits = loop_int(agent, "trace_excerpt_hits")
    ctx.tracer.excerpt_chars = loop_int(agent, "trace_excerpt_chars")
    ctx.tracer.event_chars = loop_int(agent, "trace_event_chars")
    app = build_graph(ctx)
    initial: ChainState = {
        "query": query,
        "intent": intent,
        "chain": chain_id,
        "descriptors": descriptors,
        "patient": patient,
        "snapshot": snapshot,
        "observation": "",
        "plan_collections": list(opening_names),
        "turns": [],
        "turn_index": 0,
        "done": False,
        "drug_active": False,
        "drug_step_index": 0,
        "opening_recall": dict(opening_recall or {}),
        "appended_recall": dict(appended_recall or {}),
        "recall_bucket": list(recall_bucket or []),
        "visible_recall": dict(opening_recall or {}),
        "turn_opening": {},
        "opening_ready": chain_id == "portrait" or opening_recall is not None,
        "host_note": host_note,
        "search_query": search_query,
        "prompt_kind": prompt_kind,
        "fill_mode": fill_mode,
        "one_slot": one_slot,
        "summary_overlap": False,
        "self_review_log": {"adopted": [], "skipped": []},
        "drug_on": chain_id == "medical" and not skip_drug and drug_involved(snapshot, agent),
        "skip_drug": skip_drug,
        "finish_rejects": 0,
        "finish_reject_step": "",
        "step_rounds": 0,
        "step_rounds_id": "",
        "disclosed": {},
    }
    disclose_payload: dict[str, Any] | None = None
    try:
        final = app.invoke(
            initial,
            {
                "recursion_limit": (
                    step_cap * loop_int(agent, "recursion_factor")
                    + loop_int(agent, "recursion_extra")
                )
            },
        )
        if disclose:
            disclose_payload = build_disclose(
                query=query,
                intent=intent,
                chain_id=chain_id,
                patient=final.get("patient") or patient,
                descriptors=final.get("descriptors") or descriptors,
                snapshot=final.get("snapshot") or snapshot,
                opening_recall=dict(final.get("opening_recall") or {}),
                appended_recall=dict(final.get("appended_recall") or {}),
                turn_opening=dict(final.get("turn_opening") or {}),
            )
    finally:
        if own_session:
            session.close()
    out: dict[str, Any] = {
        "intent": intent,
        "chain": True,
        "chain_id": chain_id,
        "plan_collections": list(opening_names),
        "portrait": final.get("snapshot") or snapshot,
        "turns": list(final.get("turns") or []),
        "summary": final.get("summary") or None,
        "descriptors": final.get("descriptors") or descriptors,
        "self_review": final.get("self_review_log") or {"adopted": [], "skipped": []},
    }
    if disclose_payload is not None:
        out["disclose"] = disclose_payload
    return out
