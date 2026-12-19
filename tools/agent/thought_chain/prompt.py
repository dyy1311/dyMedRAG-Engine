"""组装 ModelRequest。instruct 只放当前步与下一步。按 --state 选步骤表。"""
from __future__ import annotations

import json
from typing import Any

from tools.agent.thought_chain.config import (
    ThoughtChainError,
    lang_text,
    load_agent,
    load_n4_collections,
    loop_int,
    loop_lang,
)
from tools.agent.thought_chain.i18n import NO_MORE_EXTRA, collect_lang_texts, t
from tools.agent.thought_chain.recall import dumps_recall, hang_index, history_notice
from tools.route.detect import _is_substr

SKIP_TOKENS = frozenset({"none", "无", "未涉及", "不涉及", "skip", "跳过", "n/a", "na"})
OPENING_WHEN = frozenset({"no_spectrum", "slot_intent_mechanism", "mechanism_no_frontier"})
NO_MORE_TOKENS = frozenset(
    {
        "没有了",
        "无补充",
        "就这些",
        "没有更多",
        "不用了",
        "没有别的",
        "不需要",
        "不用补充",
        "没有了谢谢",
        "这次就到这里",
        "不需要补充",
        "没有补充",
        *NO_MORE_EXTRA,
    }
)
RETHINK_GROUPS = (
    "presentation",
    "treatment",
    "investigation_view",
    "history_view",
    "diagnosis",
)
def _steps(guide: dict[str, Any], chain: str) -> list[dict[str, Any]]:
    if chain not in {"portrait", "medical"}:
        raise ThoughtChainError("chain 必须是 portrait|medical")
    return list(guide[f"{chain}_chain"]["steps"])


def _one_slot_steps(steps: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """把同一步里的多个槽拆成一槽一步。已经是单槽的步保持不动。"""
    out: list[dict[str, Any]] = []
    for step in steps:
        fills = [str(item) for item in (step.get("fill") or [])]
        if len(fills) <= 1:
            out.append(step)
            continue
        for dotted in fills:
            item = dict(step)
            item["id"] = dotted.replace(".", "_")
            item["fill"] = [dotted]
            out.append(item)
    return out


def chain_steps(
    guide: dict[str, Any],
    chain: str,
    *,
    drug_on: bool = False,
    fill_mode: str = "comprehensive",
    one_slot: bool = False,
) -> list[dict[str, Any]]:
    """医学画像在自我审查前插入药物三槽。个人画像按 yaml 步骤原样走，不再拆成一槽一步。"""
    steps = _steps(guide, chain)
    if chain == "medical" and drug_on:
        out: list[dict[str, Any]] = []
        for step in steps:
            if str(step.get("id") or "") == "clinical":
                out.extend(list(guide.get("drug_lookup_steps") or []))
            out.append(step)
        steps = out
    if chain == "medical" and (one_slot or fill_mode == "detailed"):
        steps = _one_slot_steps(steps)
    return steps


def slot_value(snapshot: dict[str, Any], dotted: str) -> Any:
    group, _, key = str(dotted).partition(".")
    return (snapshot.get(group) or {}).get(key)


def slot_text(snapshot: dict[str, Any], dotted: str) -> str:
    val = slot_value(snapshot, dotted)
    if isinstance(val, dict):
        return str(val.get("text") or "").strip()
    return str(val or "").strip()


def slot_empty(snapshot: dict[str, Any], dotted: str) -> bool:
    val = slot_value(snapshot, dotted)
    if val is None:
        return True
    if isinstance(val, dict):
        return not str(val.get("text") or "").strip()
    return not str(val).strip()


def _is_skip(text: str) -> bool:
    t = str(text or "").strip().lower()
    if not t:
        return False
    return t in SKIP_TOKENS or t.startswith("none")


def host_prefill_text(agent: dict[str, Any], name: str) -> str:
    """host_prefills.texts 登记句。按回答语言取。缺键即配置错误。"""
    return lang_text(
        agent["host_prefills"]["texts"][name],
        loop_lang(agent),
        name=f"host_prefills.texts.{name}",
    )


def opening_fill_text(agent: dict[str, Any], when: str, dotted: str) -> str:
    """host_prefills.opening 里某 when 对应槽的固定句。"""
    lang = loop_lang(agent)
    for item in agent["host_prefills"]["opening"]:
        if str(item["when"]) == when:
            return lang_text(
                item["fill"][dotted],
                lang,
                name=f"host_prefills.opening.{item['id']}.fill.{dotted}",
            )
    raise ThoughtChainError(f"host_prefills.opening 无 when={when} 的 {dotted}")


def host_skip_texts(agent: dict[str, Any]) -> frozenset[str]:
    """登记过的宿主固定句（中英都收），用来放行证据与前沿校验。"""
    block = agent["host_prefills"]
    out: set[str] = set()
    for raw in block["texts"].values():
        out.update(collect_lang_texts(raw))
    for item in block["opening"]:
        for raw in (item.get("fill") or {}).values():
            out.update(collect_lang_texts(raw))
    return frozenset(out)


def is_host_skip(text: str, agent: dict[str, Any]) -> bool:
    """宿主写入的跳过句。不含模型原文。"""
    return str(text or "").strip() in host_skip_texts(agent)


def turn_cap_text(agent: dict[str, Any]) -> str:
    """单步轮数上限固定句。"""
    return host_prefill_text(agent, "step_turn_cap")


def turn_cap_fills(
    guide: dict[str, Any],
    chain: str,
    snapshot: dict[str, Any],
    cap: str,
) -> list[str]:
    """主步骤表里仍是轮数上限句的槽。不含 self_review / final_summary。"""
    if not cap:
        return []
    out: list[str] = []
    for step in _steps(guide, chain):
        if str(step.get("id") or "") in {"self_review", "final_summary"}:
            continue
        for dotted in step.get("fill") or []:
            name = str(dotted)
            if slot_text(snapshot, name) == cap:
                out.append(name)
    return out


def drug_involved(snapshot: dict[str, Any], agent: dict[str, Any]) -> bool:
    """药物三步看 drug_mention.names，不看正在用的 drug_review。"""
    text = slot_text(snapshot, "drug_mention.names")
    return bool(text) and not _is_skip(text) and not is_host_skip(text, agent)


def detect_slot_intent(query: str, table: dict[str, Any]) -> str:
    """treatment | mechanism。对用户原句子串。治疗优先；都未命中当治疗。"""

    def hit(key: str) -> bool:
        return any(_is_substr(query, str(word)) for word in table[key])

    if hit("treatment"):
        return "treatment"
    if hit("mechanism"):
        return "mechanism"
    return "treatment"


def _opening_when_ok(
    when: str,
    *,
    spectra: list[str] | None,
    slot_intent: str,
    query: str = "",
    agent: dict[str, Any] | None = None,
) -> bool:
    if when == "no_spectrum":
        return not any(str(x).strip() for x in (spectra or []))
    if when == "slot_intent_mechanism":
        return slot_intent == "mechanism"
    if when == "mechanism_no_frontier":
        if slot_intent != "mechanism":
            return False
        words = list((agent or {}).get("loop", {}).get("frontier_ask") or [])
        if not words:
            raise ThoughtChainError("loop.frontier_ask 不能为空")
        return not any(_is_substr(query, str(word)) for word in words)
    raise ThoughtChainError(f"未知 host_prefills.when {when}")


def _apply_fill_map(snapshot: dict[str, Any], fills: dict[str, Any]) -> tuple[dict[str, Any], list[str]]:
    """按 dotted→正文写入仍空的槽。已有正文不覆盖。"""
    written: list[str] = []
    out = snapshot
    for dotted, raw in fills.items():
        name = str(dotted)
        text = str(raw or "").strip()
        if not text or not slot_empty(out, name):
            continue
        group, _, key = name.partition(".")
        if not group or not key:
            raise ThoughtChainError(f"host_prefills.fill 不是 dotted 名: {name}")
        if out is snapshot:
            out = {k: dict(v) if isinstance(v, dict) else v for k, v in snapshot.items() if k != "gaps"}
        group_map = dict(out.get(group) or {})
        if key not in group_map:
            raise ThoughtChainError(f"host_prefills 未知画像槽 {name}")
        group_map[key] = {"text": text, "evidence_ids": []}
        out[group] = group_map
        written.append(name)
    if written:
        dropped = set(written)
        out["gaps"] = [g for g in (snapshot.get("gaps") or []) if g not in dropped]
    return out, written


def trim_mechanism_fills(agent: dict[str, Any], query: str, slot_intent: str) -> None:
    """机制题不把已锁定的治疗槽、以及未点名的前沿槽留在临床步 fill 里。"""
    if slot_intent != "mechanism":
        return
    words = list(agent["loop"]["frontier_ask"])
    drop = {"clinical.guideline_treatment"}
    if not any(_is_substr(query, str(word)) for word in words):
        drop.add("clinical.frontier")
    for step in agent["thinking_guide"]["medical_chain"]["steps"]:
        if str(step.get("id") or "") != "clinical":
            continue
        step["fill"] = [item for item in (step.get("fill") or []) if str(item) not in drop]


def apply_opening_prefills(
    snapshot: dict[str, Any],
    agent: dict[str, Any],
    *,
    spectra: list[str] | None,
    slot_intent: str,
    query: str = "",
) -> tuple[dict[str, Any], list[str], list[str]]:
    """按 host_prefills.opening 开场预填。返回快照、写入槽、已执行 id。"""
    out = snapshot
    written: list[str] = []
    applied: list[str] = []
    for item in agent["host_prefills"]["opening"]:
        when = str(item["when"])
        if when not in OPENING_WHEN:
            raise ThoughtChainError(f"未知 host_prefills.when {when}")
        if not _opening_when_ok(
            when, spectra=spectra, slot_intent=slot_intent, query=query, agent=agent
        ):
            continue
        fills = {
            str(k): lang_text(
                v,
                loop_lang(agent),
                name=f"host_prefills.opening.{item['id']}.fill.{k}",
            )
            for k, v in (item.get("fill") or {}).items()
        }
        out, keys = _apply_fill_map(out, fills)
        if keys:
            written.extend(keys)
            applied.append(str(item["id"]))
    return out, written, applied


def skip_step_patch(
    step: dict[str, Any] | None,
    snapshot: dict[str, Any],
    *,
    text: str,
) -> dict[str, Any]:
    """当前步仍空的 fill 写成宿主固定句。已有正文的槽不动。"""
    patch: dict[str, Any] = {}
    if not step:
        return patch
    for dotted in step.get("fill") or []:
        name = str(dotted)
        if slot_empty(snapshot, name):
            group, _, key = name.partition(".")
            if not group or not key:
                continue
            patch.setdefault(group, {})[key] = {
                "text": text,
                "evidence_ids": [],
            }
    return patch


def drug_slot_names(agent: dict[str, Any]) -> list[str]:
    """药物支链槽只从 thinking_guide.drug_lookup_steps 展开。"""
    out: list[str] = []
    for step in agent["thinking_guide"].get("drug_lookup_steps") or []:
        for dotted in step.get("fill") or []:
            name = str(dotted)
            if name not in out:
                out.append(name)
    return out


def required_names(
    agent: dict[str, Any],
    chain: str,
    snapshot: dict[str, Any] | None = None,
    *,
    drug_on: bool = False,
    fill_mode: str = "comprehensive",
    one_slot: bool = False,
) -> list[str]:
    del snapshot
    req: list[str] = []
    for step in chain_steps(
        agent["thinking_guide"],
        chain,
        drug_on=drug_on,
        fill_mode=fill_mode,
        one_slot=one_slot,
    ):
        for dotted in step.get("fill") or []:
            name = str(dotted)
            if name not in req:
                req.append(name)
    return req


def required_gaps(snapshot: dict[str, Any], required: list[str]) -> list[str]:
    return [g for g in required if slot_empty(snapshot, g)]


def _step_open(step: dict[str, Any], snapshot: dict[str, Any], required: set[str]) -> bool:
    fills = [str(x) for x in (step.get("fill") or [])]
    req = [f for f in fills if f in required] or fills
    return any(slot_empty(snapshot, f) for f in req)


def current_and_next(
    guide: dict[str, Any],
    chain: str,
    snapshot: dict[str, Any],
    *,
    drug_active: bool = False,
    drug_step_index: int = 0,
    required: list[str] | None = None,
    turn_cap: str = "",
    drug_on: bool = False,
    fill_mode: str = "comprehensive",
    one_slot: bool = False,
) -> tuple[dict | None, dict | None]:
    del drug_active, drug_step_index, turn_cap
    required_set = set(required or [])
    steps = chain_steps(
        guide, chain, drug_on=drug_on, fill_mode=fill_mode, one_slot=one_slot
    )
    for i, step in enumerate(steps):
        if _step_open(step, snapshot, required_set):
            nxt = steps[i + 1] if i + 1 < len(steps) else None
            return step, nxt
    return None, None


def _first_main_open(
    guide: dict[str, Any],
    chain: str,
    snapshot: dict[str, Any],
    required_set: set[str],
) -> dict | None:
    for step in _steps(guide, chain):
        if _step_open(step, snapshot, required_set):
            return step
    return None


_FUTURE_REVIEW = {
    "summary.self_review",
    "summary.disease_principle",
    "summary.judgment",
    "summary.final_summary",
    "summary.if_next",
}


def revision_targets(
    agent: dict[str, Any],
    snapshot: dict[str, Any],
    *,
    drug_on: bool,
) -> list[str]:
    """自我审查可改的医学槽：这一步之前已有正文，且没有被宿主锁死。"""
    locked = set() if drug_on else set(drug_slot_names(agent))
    out: list[str] = []
    for group, keys in agent["portrait"]["groups"].items():
        if group in {"presentation", "treatment", "investigation_view", "history_view"}:
            continue
        for key in keys:
            dotted = f"{group}.{key}"
            if dotted in _FUTURE_REVIEW or dotted in locked:
                continue
            if slot_text(snapshot, dotted):
                out.append(dotted)
    return out


def allowed_fills(
    guide: dict[str, Any],
    chain: str,
    snapshot: dict[str, Any],
    *,
    drug_active: bool = False,
    drug_step_index: int = 0,
    required: list[str] | None = None,
    turn_cap: str = "",
    drug_on: bool = False,
    fill_mode: str = "comprehensive",
    one_slot: bool = False,
    overlap: bool = False,
) -> list[str]:
    current, _ = current_and_next(
        guide,
        chain,
        snapshot,
        drug_active=drug_active,
        drug_step_index=drug_step_index,
        required=required,
        turn_cap=turn_cap,
        drug_on=drug_on,
        fill_mode=fill_mode,
        one_slot=one_slot,
    )
    if not current:
        return []
    fills = [str(x) for x in (current.get("fill") or [])]
    if overlap and "summary.if_next" in fills and "summary.final_summary" not in fills:
        fills.append("summary.final_summary")
    return fills


def resolve_search_recommend(
    raw: list[str] | None,
    *,
    spectra: list[str],
    existing: set[str],
) -> list[str]:
    """展开 {spectrum}，只保留磁盘上有的表。未命中谱则不加 L5/L6。"""
    out: list[str] = []
    seen: set[str] = set()
    for item in raw or []:
        token = str(item).strip()
        if not token:
            continue
        if "{spectrum}" in token:
            for sp in spectra:
                name = token.replace("{spectrum}", str(sp))
                if name in existing and name not in seen:
                    seen.add(name)
                    out.append(name)
            continue
        if token in existing and token not in seen:
            seen.add(token)
            out.append(token)
    return out


def _enum_token(val: Any) -> str:
    if isinstance(val, bool):
        return "true" if val else "false"
    return str(val)


def _arg_enum(arg: dict[str, Any], *, collection_enum: list[str] | None) -> list[Any] | None:
    if arg.get("enum_from") == "n4_collections":
        return list(collection_enum or [])
    enum = arg.get("enum")
    return list(enum) if enum is not None else None


def _text_lines(text: str) -> list[str]:
    return [ln.strip() for ln in str(text).splitlines() if ln.strip()]


def _append_wrapped(lines: list[str], prefix: str, text: str) -> None:
    """把说明全文写入工具表。续行与首行对齐，不再截成一句。"""
    parts = _text_lines(text)
    if not parts:
        return
    lines.append(prefix + parts[0])
    pad = " " * len(prefix)
    lines.extend(pad + p for p in parts[1:])


def _format_arg(
    arg_name: str,
    arg: dict[str, Any],
    *,
    collection_enum: list[str] | None,
    lang: str,
    tool_name: str,
) -> list[str]:
    req = t(lang, "arg_required") if arg.get("required") else t(lang, "arg_optional")
    bits = [f"{arg_name}:{arg.get('type')}", req]
    enum = _arg_enum(arg, collection_enum=collection_enum)
    if enum is not None:
        bits.append(t(lang, "enum_prefix") + ",".join(_enum_token(x) for x in enum) + "]")
    line = "    " + " ".join(bits)
    fill = lang_text(
        arg.get("how_to_fill"),
        lang,
        name=f"fill_chain_tools.{tool_name}.args.{arg_name}.how_to_fill",
    )
    parts = _text_lines(fill)
    if not parts:
        return [line]
    out = [line + " | " + parts[0]]
    out.extend("      " + p for p in parts[1:])
    return out


def tool_catalog(
    agent: dict[str, Any],
    *,
    collection_enum: list[str] | None = None,
    lang: str | None = None,
) -> str:
    """每个模型可见参数：类型、必填、枚举、when_to_use 与 how_to_fill 全文。"""
    lang = lang if lang is not None else loop_lang(agent)
    lines = []
    for name, spec in (agent.get("fill_chain_tools") or {}).items():
        purpose = lang_text(
            spec.get("purpose"), lang, name=f"fill_chain_tools.{name}.purpose"
        )
        lines.append(f"- {name}: {purpose}")
        when = lang_text(
            spec.get("when_to_use"), lang, name=f"fill_chain_tools.{name}.when_to_use"
        )
        if when:
            _append_wrapped(lines, f"  {t(lang, 'when_label')}: ", when)
        lines.append(f"  {t(lang, 'args_label')}:")
        args = spec.get("args") or {}
        if not args:
            lines.append(f"    {t(lang, 'none_token')}")
        for arg_name, arg in args.items():
            lines.extend(
                _format_arg(
                    arg_name,
                    arg,
                    collection_enum=collection_enum,
                    lang=lang,
                    tool_name=name,
                )
            )
    return "\n".join(lines)


def patch_skeleton(fills: list[str]) -> str:
    """本步 portrait_patch 的合法骨架。组名来自 fill，不是步骤 id。"""
    tree: dict[str, dict[str, Any]] = {}
    for dotted in fills:
        group, _, key = str(dotted).partition(".")
        if not group or not key:
            continue
        tree.setdefault(group, {})[key] = {"text": "", "evidence_ids": []}
    return json.dumps({"action": "patch", "portrait_patch": tree}, ensure_ascii=False)


def no_more_info(updates: dict[str, str] | None) -> bool:
    """用户本轮未再提供有效个体信息（空答复或明确说没有了/就这些）。"""
    if not updates:
        return True
    values = [str(v).strip() for v in updates.values() if str(v).strip()]
    if not values:
        return True
    done = {t.lower() for t in NO_MORE_TOKENS}
    return all(v.lower() in done for v in values)


def rethink_query(
    new_info: str,
    descriptors: str,
    snapshot: dict[str, Any],
    *,
    chars: int,
) -> str:
    """新增 + 个体槽描述 + 表现/治疗/检查/既往/诊断槽原文，供再评估召回。"""
    parts: list[str] = []
    for raw in (new_info, descriptors):
        text = str(raw or "").strip()
        if text:
            parts.append(text)
    for group in RETHINK_GROUPS:
        payload = snapshot.get(group) or {}
        if not isinstance(payload, dict):
            continue
        for key, val in payload.items():
            if isinstance(val, dict):
                bit = str(val.get("text") or "").strip()
            else:
                bit = str(val or "").strip()
            if bit:
                parts.append(bit)
    blob = " ".join(parts)
    return blob[:chars]


def answer_lang_rule(lang: str) -> str:
    """面向用户正文与画像槽语言。协议键名仍英文。"""
    return t(lang, "answer_lang_rule")


def step_ask(step: dict[str, Any] | None, lang: str, *, empty_key: str) -> str:
    """步骤 ask 按回答语言取句。无当前步用 empty_key。"""
    if not step:
        return t(lang, empty_key)
    sid = str(step.get("id") or "?")
    return lang_text(step.get("ask"), lang, name=f"thinking_guide.step.{sid}.ask")


def _recall_message(lang: str, key: str, recall: dict | None) -> dict[str, str]:
    return {"role": "user", "content": t(lang, key) + dumps_recall(recall)}


def _state_rules(
    chain: str,
    step_id: str,
    *,
    guide: dict[str, Any],
    lang: str,
    descriptors: str = "",
    snapshot: dict[str, Any] | None = None,
    cap: str = "",
    review_allowed: str = "",
    fills: list[str] | None = None,
) -> str:
    del guide, descriptors, snapshot, cap
    fill_set = {str(x) for x in (fills or [])}
    lines: list[str] = []
    if step_id == "clinical":
        lines.append(t(lang, "clinical_rule"))
    # 用药清单的格式。个人画像一步里它只约束这一个槽，不代替对其余槽的填写。
    if step_id == "drug_review" or "treatment.drug_review" in fill_set:
        lines.append(t(lang, "drug_review_rule"))
    if "drug_mention.names" in fill_set:
        lines.append(t(lang, "drug_mention_rule"))
    if step_id in {"identify", "safety", "why"}:
        lines.append(t(lang, "drug_subchain_rule"))
    if step_id == "self_review":
        lines.append(
            t(
                lang,
                "self_review_rule",
                allowed=review_allowed or "（无）",
            )
        )
    if "summary.final_summary" in fill_set:
        lines.append(t(lang, "final_pack_rule"))
    if step_id == "if_next" or step_id == "summary_if_next":
        lines.append("summary.if_next 只写下一步要问的个人事实，或写「无需询问」。不要写入 final_summary。\n" if lang == "zh" else "summary.if_next is only the next personal fact to ask, or 无需询问. Do not write it into final_summary.\n")
    return ("\n".join(lines) + "\n") if lines else ""


def _stable_system(agent: dict[str, Any], names: list[str], *, chain: str, prompt_kind: str) -> str:
    """跨轮字节不变，放 messages[0]，供前缀缓存。"""
    lang = loop_lang(agent)
    guide = agent["thinking_guide"]
    block = guide[f"{chain}_chain"]["system_prompt"]
    if chain == "medical":
        head = lang_text(block[prompt_kind], lang, name=f"medical_chain.system_prompt.{prompt_kind}")
        tail = (
            t(lang, "system_json")
            + t(lang, "system_finish")
            + t(lang, "system_mechanism")
            + t(lang, "system_no_dx")
            + t(lang, "system_opening")
            + t(lang, "system_tools_header")
            + f"{tool_catalog(agent, collection_enum=names, lang=lang)}\n"
        )
    else:
        head = lang_text(block, lang, name="portrait_chain.system_prompt")
        tail = t(lang, "system_json") + t(lang, "system_portrait_close")
    return head + "\n" + answer_lang_rule(lang) + tail


def build_messages(
    *,
    query: str,
    chain_id: str,
    descriptors: str,
    snapshot: dict[str, Any],
    observation: str,
    repo=None,
    collection_enum: list[str] | None = None,
    drug_active: bool = False,
    drug_step_index: int = 0,
    spectra: list[str] | None = None,
    existing_tables: list[str] | None = None,
    agent: dict[str, Any] | None = None,
    opening_recall: dict | None = None,
    appended_recall: dict | None = None,
    drug_on: bool = False,
    prompt_kind: str = "full",
    host_note: str = "",
    fill_mode: str = "comprehensive",
    one_slot: bool = False,
    overlap: bool = False,
) -> list[dict[str, str]]:
    chain = chain_id
    agent = agent if agent is not None else load_agent(repo=repo)
    lang = loop_lang(agent)
    names = list(collection_enum) if collection_enum is not None else load_n4_collections(repo=repo)
    guide = agent["thinking_guide"]
    required = required_names(
        agent, chain, snapshot, drug_on=drug_on, fill_mode=fill_mode, one_slot=one_slot
    )
    cap = turn_cap_text(agent)
    current, nxt = current_and_next(
        guide,
        chain,
        snapshot,
        drug_active=drug_active,
        drug_step_index=drug_step_index,
        required=required,
        turn_cap=cap,
        drug_on=drug_on,
        fill_mode=fill_mode,
        one_slot=one_slot,
    )
    cur_ask = step_ask(current, lang, empty_key="ask_done")
    nxt_ask = step_ask(nxt, lang, empty_key="ask_none")
    cur_id = str((current or {}).get("id") or "done")
    fills = allowed_fills(
        guide,
        chain,
        snapshot,
        drug_active=drug_active,
        drug_step_index=drug_step_index,
        required=required,
        turn_cap=cap,
        drug_on=drug_on,
        fill_mode=fill_mode,
        one_slot=one_slot,
        overlap=overlap,
    )
    allowed = ", ".join(fills) if fills else t(lang, "allowed_none")
    groups = sorted({str(x).split(".", 1)[0] for x in fills if "." in str(x)})
    evidence_required = set(agent["portrait"].get("evidence_required") or [])
    evidence_set_id = set(agent["portrait"].get("evidence_set_id") or [])
    need_evidence = [x for x in fills if x in evidence_required]
    need_set_id = [x for x in fills if x in evidence_set_id]
    need_text_id = [x for x in need_evidence if x not in evidence_set_id]
    recommend = resolve_search_recommend(
        list((current or {}).get("search_recommend") or []),
        spectra=list(spectra or []),
        existing=set(existing_tables or names),
    )
    if fills:
        patch_rule = t(
            lang,
            "patch_rule",
            cur_id=cur_id,
            groups=groups,
            skeleton=patch_skeleton(fills),
        )
    else:
        patch_rule = t(lang, "patch_done")
    if need_evidence:
        parts = []
        if need_text_id:
            parts.append(t(lang, "evidence_text_id", slots=need_text_id))
        if need_set_id:
            parts.append(t(lang, "evidence_set_id", slots=need_set_id))
        evidence_rule = t(lang, "evidence_head") + " ".join(parts) + t(lang, "evidence_tail")
        if "summary.disease_principle" in need_text_id and slot_empty(snapshot, "summary.disease_principle"):
            evidence_rule += t(lang, "principle_skip", skip=host_prefill_text(agent, "finish_skip"))
    elif chain == "portrait":
        evidence_rule = "个人画像的 evidence_ids 固定为空列表。\n" if lang == "zh" else "Personal portrait evidence_ids stay an empty list.\n"
    else:
        evidence_rule = t(lang, "evidence_none")
    rec_line = (
        t(lang, "rec_line", recommend=",".join(recommend))
        if recommend
        else t(lang, "rec_none")
    )
    books = hang_index(
        opening_recall,
        appended_recall,
        books=loop_int(agent, "turn_hang_books"),
    )
    if books:
        hang_line = t(lang, "hang_index_head") + "\n".join(
            t(lang, "hang_index_line", **row) for row in books
        ) + "\n"
    else:
        hang_line = t(lang, "hang_index_none")
    next_fills = [str(x) for x in ((nxt or {}).get("fill") or [])]
    if next_fills == ["summary.if_next"]:
        nxt_line = t(lang, "followup_preview")
    elif next_fills:
        nxt_line = t(lang, "next_forbid", fills=", ".join(next_fills), ask=nxt_ask)
    else:
        nxt_line = t(lang, "next_ask", ask=nxt_ask)
    turn = (
        t(
            lang,
            "turn_header",
            state=chain,
            cur_id=cur_id,
            allowed=allowed,
            ask=cur_ask,
        )
        + nxt_line
        + _state_rules(
            chain,
            cur_id,
            guide=guide,
            lang=lang,
            descriptors=descriptors,
            snapshot=snapshot,
            cap=cap,
            review_allowed="、".join(revision_targets(agent, snapshot, drug_on=drug_on)),
            fills=list(fills),
        )
        + patch_rule
        + hang_line
        + rec_line
        + evidence_rule
        + history_notice(lang, opening_recall)
    )
    payload = {
        "question": query,
        "chain": chain,
        "descriptors": descriptors,
        "portrait": {k: v for k, v in snapshot.items() if k != "gaps"},
        "gaps": snapshot.get("gaps") or [],
        "required_gaps": required_gaps(snapshot, required),
        "current_step": cur_id,
    }
    info = observation or t(lang, "no_observation")
    if str(host_note or "").strip():
        info = str(host_note).strip() + "\n" + info
    return [
        {"role": "system", "content": _stable_system(agent, names, chain=chain, prompt_kind=prompt_kind)},
        _recall_message(lang, "opening_recall_prefix", opening_recall),
        _recall_message(lang, "appended_recall_prefix", appended_recall),
        {"role": "user", "content": t(lang, "turn_prefix") + turn},
        {"role": "user", "content": json.dumps(payload, ensure_ascii=False)},
        {"role": "user", "content": t(lang, "obs_prefix") + info},
    ]
