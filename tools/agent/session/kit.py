"""会话层要用的现成能力。不要在这里填 S1–S6 的业务。

主 agent 是普通 Python 函数。思考链已经编好，当作一个会填画像的工具来调。
不要 import langgraph，不要改 graph.py 的节点表。
"""
from __future__ import annotations

import json
import os
from pathlib import Path
from typing import TYPE_CHECKING, Any, Callable

if TYPE_CHECKING:
    from tools.agent.thought_chain.tools import RetrievalSession

from tools.retrieval.timing import measure
from tools.agent.session.review import PORTRAIT_FACT_GROUPS
from tools.agent.thought_chain.config import load_agent, load_patient_schema, loop_int, loop_lang
from tools.agent.thought_chain.patient import fold_descriptors, slots_to_patient
from tools.agent.thought_chain.prompt import slot_text
from tools.agent.thought_chain.recall import hits_to_recall, merge_records, seen_keys
from tools.route.chain import empty_chain

ROOT = Path(__file__).resolve().parents[3]
Incoming = tuple[str, dict[str, Any], bool]


def store_data_dir() -> Path:
    """XDG 用户数据目录下的 medirag。库文件名由调用方拼，不要写进四目录。"""
    xdg = os.environ.get("XDG_DATA_HOME")
    root = Path(xdg) if xdg else Path.home() / ".local" / "share"
    return root / "medirag"


def patient_schema(*, repo: Path | None = None) -> dict[str, Any]:
    """个体槽有哪些字段。建表和校验只认这一份。"""
    return load_patient_schema(repo=repo)


def patient_descriptors(
    patient: dict[str, Any],
    *,
    lang: str | None = None,
    repo: Path | None = None,
) -> str:
    """固有槽折成给模型看的句子。不要把英文字段名当 JSON 键送进子图。"""
    schema = load_patient_schema(repo=repo)
    if lang is None:
        lang = loop_lang(load_agent(repo=repo))
    return fold_descriptors(patient, schema=schema, lang=lang)


def bind_patient(
    patient: dict[str, Any],
    *,
    query: str,
    repo: Path | None = None,
) -> tuple[dict[str, Any], str, list[str]]:
    """校验内存槽、打开谱追踪、折描述句。返回 (槽, 描述句, 命中谱)。"""
    lang = loop_lang(load_agent(repo=repo))
    return slots_to_patient(
        patient, query=query, repo=repo, lang=lang
    )


def empty_portrait(*, repo: Path | None = None) -> dict[str, Any]:
    """空思考链画像。新问题才用。延展不要从这里开。"""
    return empty_chain(agent=load_agent(repo=repo))


def clear_summary(portrait: dict[str, Any], *, repo: Path | None = None) -> dict[str, Any]:
    """只清空 summary 四槽，机制和诊断留下。延展进补充链之前用。"""
    from tools.agent.thought_chain.graph import _null_summary

    return _null_summary(portrait, load_agent(repo=repo))


def portrait_facts(portrait: dict[str, Any] | None) -> dict[str, Any]:
    """rethink_pre_review 只要这四组临时事实。"""
    src = portrait or {}
    return {name: dict(src.get(name) or {}) for name in PORTRAIT_FACT_GROUPS}


def slot_value_text(portrait: dict[str, Any], dotted: str) -> str:
    """读画像里某一格的正文。空串表示没填。"""
    return slot_text(portrait, dotted)


def incoming_from_recall(
    bucket: dict[str, list[dict[str, Any]]] | None,
    *,
    skip_if_unit_seen: bool = True,
) -> list[Incoming]:
    """召回块收成 merge_records / fold_opening 的 incoming。"""
    out: list[Incoming] = []
    for cid, rows in (bucket or {}).items():
        for rec in rows or []:
            if isinstance(rec, dict):
                out.append((str(cid), rec, skip_if_unit_seen))
    return out


@measure("plan_tables")
def plan_tables(
    query: str,
    intent: str,
    *,
    patient: dict[str, Any] | None = None,
    repo: Path | None = None,
    attach_anchor: bool = True,
) -> list[str]:
    """本轮 N4 用哪些表。不改路由算法。

    attach_anchor 为假时，query 已经含诊断锚点，不再拼第二次。
    """
    import yaml
    from tools.retrieval.config import load_rag, terms_paths
    from tools.retrieval.terms import load_glossaries
    from tools.route.detect import detect_disease_keys_aligned, detect_hit_subjects
    from tools.route.probe import bundle_collections, existing_tables
    from tools.route.route import route

    root = repo or ROOT
    rag = load_rag(root)
    corpus = yaml.safe_load((root / "corpus_config.yaml").read_text(encoding="utf-8"))
    cfg = bundle_collections(rag, corpus)
    existing = set(existing_tables(root, rag))
    aliases = rag.get("route_hit_aliases") or {}
    gloss = load_glossaries(terms_paths(root, rag))
    anchor = ""
    if attach_anchor and patient:
        anchor = str((patient.get("current") or {}).get("diagnosis_anchor") or "")
    detected = f"{query} {anchor}".strip() if anchor else str(query or "")
    disease_keys = detect_disease_keys_aligned(
        detected, rag["route_disease_aliases"], gloss
    )
    hit_subjects = detect_hit_subjects(detected, aliases)
    plan = route(
        intent,
        disease_keys=disease_keys,
        hit_subjects=hit_subjects,
        drug_keys=[],
        collections_cfg=cfg,
        existing_tables=existing,
    )
    return list(plan.collections)


@measure("opening_incoming")
def opening_incoming(
    query: str,
    collections: list[str],
    *,
    session: RetrievalSession | None = None,
    repo: Path | None = None,
) -> list[Incoming]:
    """本轮开场 N4+hang，收成 fold_opening 的 incoming。不改检索公式。"""
    from tools.agent.session import retrieval_history
    from tools.agent.thought_chain.tools import RetrievalSession
    from tools.wiki.hang import attach_hangs, wiki_hang_config

    root = repo or ROOT
    owns_session = session is None
    if session is None:
        agent = load_agent(repo=root)
        session = RetrievalSession(
            root, observation_hits=loop_int(agent, "observation_hits"),
            observation_hit_chars=loop_int(agent, "observation_hit_chars"),
        )
    try:
        session.default_collections = list(collections)
        with retrieval_history.search("opening", "retrieve", {"query": query, "collections": collections}) as trace:
            hits = session.hybrid(query, collections)
            hang_mode, hang_divisor = wiki_hang_config(root)
            if hang_mode == "mandatory":
                hits = attach_hangs(
                    hits,
                    hang_mode=hang_mode,
                    hang_divisor=hang_divisor,
                    repo=root,
                )
            recall = hits_to_recall(hits, session.observation_hits, session.observation_hit_chars)
            if trace:
                trace.result(hits, recall)
        return incoming_from_recall(recall, skip_if_unit_seen=True)
    finally:
        if owns_session:
            session.close()


def format_pre_review(review: dict[str, Any]) -> str:
    """按 round_id 披露既往 query/drug，再按槽 git diff。禁止四组整包对拍。"""
    lines = ["延展预审（宿主，未调模型）"]
    previous = list(review.get("previous_echo") or [])
    previous = sorted(previous, key=lambda row: int(row.get("round_id") or 0))
    if previous:
        lines.append("既往轮次")
        for block in previous:
            rid = block.get("round_id")
            lines.append(f"round_id={rid}")
            lines.append(f"query: {block.get('query') or ''}")
            lines.append(f"drug: {block.get('drug') or ''}")
    query = review.get("query") or {}
    lines.append("本轮对照（按槽）")
    lines.append(f"query.last_echo: {query.get('last_echo') or ''}")
    lines.append(f"query.current_echo: {query.get('current_echo') or ''}")
    profile = review.get("profile") or {}
    lines.append("patient: " + json.dumps(profile.get("patient") or {}, ensure_ascii=False))
    slots = profile.get("slots") or {}
    changed = [name for name, row in slots.items() if (row or {}).get("changed")]
    kept = [name for name, row in slots.items() if not (row or {}).get("changed")]
    if changed:
        lines.append("变槽")
        for dotted in changed:
            row = slots[dotted] or {}
            lines.append(f"{dotted}:")
            lines.append(f"  previous: {row.get('previous') or ''}")
            lines.append(f"  last: {row.get('last') or ''}")
            lines.append(f"  current: {row.get('current') or ''}")
    if kept:
        lines.append("未变槽 " + ", ".join(f"{name}: keep" for name in kept))
    lines.append("drug: " + json.dumps(review.get("drug") or {}, ensure_ascii=False))
    lines.append(f"applied_followup: {bool(review.get('applied_followup'))}")
    return "\n".join(lines)


def opening_query(
    user_text: str,
    portrait: dict[str, Any],
    *,
    anchor: str = "",
    repo: Path | None = None,
) -> str:
    """开场检索句：原话，有内容的个人四组，有内容的诊断锚点。不拼医学画像，不拼差异。"""
    from tools.agent.thought_chain.config import load_agent, loop_int
    from tools.agent.thought_chain.prompt import _is_skip, slot_text

    spoken = str(user_text or "").strip()
    slots: list[str] = []
    groups = ("presentation", "treatment", "investigation_view", "history_view")
    for group in groups:
        block = portrait.get(group) or {}
        if not isinstance(block, dict):
            continue
        for key in block:
            dotted = f"{group}.{key}"
            text = slot_text(portrait, dotted).strip()
            if not text or text == "未提供" or _is_skip(text):
                continue
            slots.append(f"{dotted}: {text}")
    anchor_text = str(anchor or "").strip()

    def _pack(head: str, middle: list[str], tail: str) -> str:
        parts = [head, *middle]
        if tail:
            parts.append(tail)
        return "\n".join(part for part in parts if part)

    cap = loop_int(load_agent(repo=repo), "opening_query_chars")
    text = _pack(spoken, slots, anchor_text)
    while len(text) > cap and slots:
        slots.pop()
        text = _pack(spoken, slots, anchor_text)
    if len(text) > cap and spoken:
        room = cap - (len(anchor_text) + 1 if anchor_text else 0)
        if room < 1:
            spoken = spoken[:cap]
            anchor_text = ""
        else:
            spoken = spoken[:room]
        text = _pack(spoken, [], anchor_text)
    return text


def union_collections(
    detected: list[str],
    hint: list[str],
    *,
    repo: Path | None = None,
) -> list[str]:
    """hint 池与本轮命中取并集，再按 route 的稳定顺序重排。"""
    import yaml
    from tools.retrieval.config import load_rag
    from tools.route.probe import bundle_collections, existing_tables
    from tools.route.route import route

    root = repo or ROOT
    rag = load_rag(root)
    corpus = yaml.safe_load((root / "corpus_config.yaml").read_text(encoding="utf-8"))
    cfg = bundle_collections(rag, corpus)
    existing = set(existing_tables(root, rag))
    names: list[str] = []
    seen: set[str] = set()
    for name in list(hint or []) + list(detected or []):
        item = str(name or "").strip()
        if not item or item in seen or item not in existing:
            continue
        seen.add(item)
        names.append(item)
    if not names:
        return []
    plan = route(
        "medical",
        disease_keys=[],
        hit_subjects=[],
        drug_keys=[],
        collections_cfg=cfg,
        existing_tables=existing,
        only=names,
    )
    return list(plan.collections)


def run_fill_chain(
    *,
    query: str,
    intent: str = "medical",
    chain_id: str = "medical",
    patient: dict[str, Any] | None = None,
    patient_path: Path | None = None,
    snapshot: dict[str, Any] | None = None,
    opening_recall: dict[str, list[dict[str, Any]]] | None = None,
    appended_recall: dict[str, list[dict[str, Any]]] | None = None,
    host_note: str = "",
    skip_drug: bool = False,
    disclose: bool = True,
    tracer=None,
    repo: Path | None = None,
    complete_fn: Callable[..., str] | None = None,
) -> dict[str, Any]:
    """把思考链当工具调。不要自己 new StateGraph。

    新问题：不传 snapshot / opening_recall，链自己开场检索。
    延展：先 fold_opening，再把新开场和清空后的 summary 传进来。
    """
    from tools.agent.thought_chain.loop import run_thought_chain

    return run_thought_chain(
        query=query,
        intent=intent,
        chain_id=chain_id,
        patient_path=patient_path,
        patient=patient,
        snapshot=snapshot,
        opening_recall=opening_recall,
        appended_recall=appended_recall,
        host_note=host_note,
        skip_drug=skip_drug,
        disclose=disclose,
        tracer=tracer,
        repo=repo,
        complete_fn=complete_fn,
        chain=True,
    )


# 实现 fold_opening 时用这两个，不要另写去重。
__all__ = [
    "Incoming",
    "PORTRAIT_FACT_GROUPS",
    "bind_patient",
    "clear_summary",
    "empty_portrait",
    "format_pre_review",
    "incoming_from_recall",
    "merge_records",
    "opening_incoming",
    "patient_descriptors",
    "patient_schema",
    "plan_tables",
    "portrait_facts",
    "run_fill_chain",
    "seen_keys",
    "slot_value_text",
    "store_data_dir",
]
