"""思考链主循环：每轮重注入快照与召回块，一次一条本轮事件。"""
from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any, Callable

from tools.agent.label_ids import has_uuid_id, label_ids_in_text
from tools.agent.thought_chain.config import ThoughtChainError, load_agent, loop_lang
from tools.agent.thought_chain.i18n import frontier_ok, t
from tools.agent.thought_chain.prompt import (
    allowed_fills,
    current_and_next,
    is_host_skip,
    required_names,
    slot_empty,
    slot_text,
    slot_value,
    turn_cap_text,
)
from tools.agent.thought_chain.tools import RetrievalSession
from tools.agent.thought_chain.trace import ChainTrace
from tools.retrieval.config import load_rag
from tools.retrieval.l2 import is_set_id
from tools.route.detect import disease_terms_for_query

ROOT = Path(__file__).resolve().parents[3]
_SYMPTOM_SPLIT = re.compile(r"[\s,，、;；。．./／]+")


def _bare_disease_entity(text: str) -> bool:
    """整句或切分后每段都是谱病名，则视为无症状描述的病名实体。"""
    blob = text.strip().strip("。．.、；;，,")
    if not blob:
        return False
    rag = load_rag(ROOT)
    if rag["collections"]["l3"]["status"] == "reserved":
        groups = rag["route_disease_aliases"].values()
    else:
        groups = (pack.get("all_terms") or [] for pack in disease_terms_for_query().values())
    terms = {str(w).strip().casefold() for words in groups for w in words if str(w).strip()}
    if blob.casefold() in terms:
        return True
    pieces = [p for p in _SYMPTOM_SPLIT.split(blob) if p]
    return bool(pieces) and all(p.casefold() in terms for p in pieces)


def evidence_id_list(value: Any, *, lang: str, dotted: str) -> list[str]:
    """证据编号必须是字符串列表。字符串不能被拆成单个字符。"""
    if value is None:
        return []
    if not isinstance(value, list) or not all(isinstance(item, str) and item.strip() for item in value):
        raise ThoughtChainError(t(lang, "err_evidence_ids", dotted=dotted))
    return list(value)


def _repair_revision_head(text: str) -> str:
    """revisions 里写成 [slot": 或 ["slot": 的每一条，补上对象开头的 {。"""
    import re

    match = re.search(r'"revisions"\s*:\s*\[', text)
    if match is None:
        return text
    i = match.end()
    n = len(text)
    out: list[str] = [text[:i]]
    arr_depth = 1
    brace = 0
    in_str = False
    esc = False
    expect_item = True
    while i < n and arr_depth:
        ch = text[i]
        if in_str:
            out.append(ch)
            if esc:
                esc = False
            elif ch == "\\":
                esc = True
            elif ch == '"':
                in_str = False
            i += 1
            continue
        if expect_item and arr_depth == 1 and brace == 0 and ch in " \t\r\n":
            out.append(ch)
            i += 1
            continue
        if expect_item and arr_depth == 1 and brace == 0:
            rest = text[i:]
            if rest.startswith('slot"'):
                out.append('{"slot"')
                i += 5
                brace += 1
                expect_item = False
                continue
            if rest.startswith('"slot"'):
                out.append("{")
                brace += 1
                expect_item = False
        if ch == '"':
            in_str = True
            expect_item = False
        elif ch == "{":
            brace += 1
            expect_item = False
        elif ch == "}":
            if brace:
                brace -= 1
        elif ch == "[":
            arr_depth += 1
            expect_item = False
        elif ch == "]":
            arr_depth -= 1
        elif ch == "," and arr_depth == 1 and brace == 0:
            expect_item = True
        else:
            if not ch.isspace():
                expect_item = False
        out.append(ch)
        i += 1
    out.append(text[i:])
    return "".join(out)


def load_json_object(raw: str, *, lang: str = "zh") -> dict[str, Any]:
    """从模型返回里取出唯一 JSON 对象。围栏与前后废话剥掉。"""
    def unique_object(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
        obj = dict(pairs)
        if len(obj) != len(pairs):
            raise ThoughtChainError(t(lang, "err_duplicate_key"))
        return obj

    text = (raw or "").strip()
    if text.startswith("```"):
        lines = text.splitlines()
        if lines and lines[0].startswith("```"):
            lines = lines[1:]
        if lines and lines[-1].strip() == "```":
            lines = lines[:-1]
        text = "\n".join(lines).strip()
    start = text.find("{")
    end = text.rfind("}")
    if start >= 0 and end > start:
        text = text[start : end + 1]
    text = _repair_revision_head(text)
    try:
        obj, idx = json.JSONDecoder(object_pairs_hook=unique_object).raw_decode(text)
    except json.JSONDecodeError as exc:
        raise ThoughtChainError(t(lang, "err_not_json", exc=exc)) from exc
    tail = text[idx:].strip()
    if tail and set(tail) <= {"}"}:
        tail = ""
    if tail:
        try:
            json.JSONDecoder().raw_decode(tail)
        except json.JSONDecodeError:
            tail = ""
        else:
            raise ThoughtChainError(t(lang, "err_two_json"))
    if not isinstance(obj, dict):
        raise ThoughtChainError(t(lang, "err_not_object"))
    return obj


_TOOL_KEYS = frozenset({"action", "name", "tool", "args", "arguments", "portrait_patch"})
_NOT_A_TOOL_NAME = frozenset({"tool", "patch", "finish"})


def _tool_name(obj: dict[str, Any]) -> str:
    """工具名只认 name，其次认误写的 tool。动作名不算工具名。"""
    for key in ("name", "tool"):
        val = obj.get(key)
        if isinstance(val, str) and val.strip() and val.strip() not in _NOT_A_TOOL_NAME:
            return val.strip()
    return ""


def parse_action(
    raw: str, *, lang: str = "zh", step_id: str | None = None,
    agent: dict[str, Any] | None = None,
) -> dict[str, Any]:
    obj = load_json_object(raw, lang=lang)
    action = obj.get("action")
    if action not in ("tool", "patch", "finish"):
        raise ThoughtChainError(t(lang, "err_action"))
    if action == "tool":
        if "portrait_patch" in obj:
            raise ThoughtChainError(t(lang, "err_tool_patch"))
        if ("name" in obj and "tool" in obj) or ("args" in obj and "arguments" in obj):
            raise ThoughtChainError(t(lang, "err_tool_shape"))
        name = _tool_name(obj)
        args = obj.get("args", obj.get("arguments"))
        flat = {key: value for key, value in obj.items() if key not in _TOOL_KEYS}
        if flat:
            # 兼容旧的平铺参数，但不能让两处参数相互覆盖。
            if "args" in obj or "arguments" in obj:
                raise ThoughtChainError(t(lang, "err_tool_shape"))
            tools = (agent if agent is not None else load_agent())["fill_chain_tools"]
            allowed_args = tools.get(name, {}).get("args") or {}
            if flat.keys() - allowed_args.keys():
                raise ThoughtChainError(t(lang, "err_tool_shape"))
            args = flat
        if not name or not isinstance(args, dict):
            raise ThoughtChainError(t(lang, "err_tool_shape"))
        return {"action": "tool", "name": name, "args": args}
    if action == "patch":
        if not isinstance(obj.get("portrait_patch"), dict):
            raise ThoughtChainError(t(lang, "err_patch_shape"))
        if "name" in obj:
            raise ThoughtChainError(t(lang, "err_patch_name"))
        allowed = {"action", "portrait_patch"}
        if step_id != "self_review":
            allowed.add("gaps")
        if step_id in (None, "self_review"):
            allowed.add("revisions")
        if obj.keys() - allowed:
            raise ThoughtChainError(t(lang, "err_patch_extra"))
    if action == "finish":
        if len(obj) != 1:
            raise ThoughtChainError(t(lang, "err_finish_mix"))
    return obj


def parse_direct_answer(raw: str, *, lang: str = "zh", label_ids: set[str] | None = None) -> str:
    """关思考链直答：只允许 {\"answer\": \"...\"}。"""
    obj = load_json_object(raw, lang=lang)
    extra = set(obj) - {"answer"}
    if extra:
        raise ThoughtChainError(t(lang, "err_direct_extra"))
    if "answer" not in obj:
        raise ThoughtChainError(t(lang, "err_direct_shape"))
    text = str(obj.get("answer") or "").strip()
    if not text:
        raise ThoughtChainError(t(lang, "err_direct_empty"))
    if label_ids is not None and label_ids_in_text(text, bare=bool(label_ids)) - label_ids:
        raise ThoughtChainError(t(lang, "err_direct_set_id"))
    return text


def apply_patch_slots(
    snapshot: dict[str, Any],
    patch: dict[str, Any],
    *,
    agent: dict[str, Any],
    allowed: set[str],
    required: list[str] | None = None,
    allow_empty: bool = True,
    visible: set[str] | None = None,
) -> tuple[dict[str, Any], list[str]]:
    """在显式 allowed 集合内校验并写槽；步骤指针由 full/rethink 各自负责。"""
    evidence_required = set(agent["portrait"].get("evidence_required") or [])
    evidence_set_id = set(agent["portrait"].get("evidence_set_id") or [])
    required_set = set(required or [])
    lang = loop_lang(agent)
    allowed_s = sorted(allowed)
    out = {k: dict(v) if isinstance(v, dict) else v for k, v in snapshot.items() if k != "gaps"}
    written: list[str] = []
    for group, slots in patch.items():
        if group not in out or not isinstance(slots, dict):
            raise ThoughtChainError(
                t(lang, "err_unknown_group", group=group, allowed=allowed_s)
            )
        for key, val in slots.items():
            dotted = f"{group}.{key}"
            if dotted not in allowed:
                raise ThoughtChainError(
                    t(lang, "err_step_fill", dotted=dotted, allowed=allowed_s)
                )
            if key not in out[group]:
                raise ThoughtChainError(t(lang, "err_unknown_slot", dotted=dotted))
            if val is None:
                if not allow_empty:
                    raise ThoughtChainError(t(lang, "err_required_empty", dotted=dotted))
                out[group][key] = None
                continue
            if not isinstance(val, dict) or "text" not in val:
                raise ThoughtChainError(t(lang, "err_slot_shape", dotted=dotted))
            text = str(val.get("text") or "").strip()
            ids = evidence_id_list(val.get("evidence_ids"), lang=lang, dotted=dotted)
            if visible is not None and ids:
                unknown = [item for item in ids if item not in visible]
                if unknown:
                    raise ThoughtChainError(
                        t(lang, "evidence_unknown", dotted=dotted, ids=",".join(unknown))
                    )
            if dotted == "summary.final_summary" and visible is not None:
                cited = {item.lower() for item in ids}
                if label_ids_in_text(text, bare=has_uuid_id(cited)) - cited:
                    raise ThoughtChainError(t(lang, "err_summary_set_id"))
            if dotted in required_set and not text:
                raise ThoughtChainError(t(lang, "err_required_empty", dotted=dotted))
            if not text and not allow_empty:
                raise ThoughtChainError(t(lang, "err_required_empty", dotted=dotted))
            host_skip = is_host_skip(text, agent)
            if dotted in evidence_required and text and not ids and not host_skip:
                raise ThoughtChainError(t(lang, "err_need_ids", dotted=dotted))
            if dotted in evidence_set_id and text and not host_skip:
                if not any(is_set_id(str(x)) for x in ids):
                    raise ThoughtChainError(t(lang, "err_need_set_id", dotted=dotted))
            if dotted == "clinical.frontier" and text and not host_skip:
                if not frontier_ok(text, lang):
                    raise ThoughtChainError(t(lang, "err_frontier"))
            if not text:
                out[group][key] = None
                continue
            if dotted == "mechanism.symptoms" and not host_skip and _bare_disease_entity(text):
                raise ThoughtChainError(t(lang, "err_symptoms_disease", dotted=dotted))
            out[group][key] = {"text": text, "evidence_ids": ids}
            written.append(dotted)
    return out, written


def apply_patch(
    snapshot: dict[str, Any],
    patch: dict[str, Any],
    *,
    agent: dict[str, Any],
    chain_id: str,
    drug_on: bool = False,
    fill_mode: str = "comprehensive",
    one_slot: bool = False,
    overlap: bool = False,
    visible: set[str] | None = None,
) -> dict[str, Any]:
    chain = chain_id
    guide = agent["thinking_guide"]
    required = required_names(
        agent, chain, snapshot, drug_on=drug_on, fill_mode=fill_mode, one_slot=one_slot
    )
    allowed = set(
        allowed_fills(
            guide,
            chain,
            snapshot,
            required=required,
            turn_cap=turn_cap_text(agent),
            drug_on=drug_on,
            fill_mode=fill_mode,
            one_slot=one_slot,
            overlap=overlap,
        )
    )
    out, _written = apply_patch_slots(
        snapshot,
        patch,
        agent=agent,
        allowed=allowed,
        required=required,
        allow_empty=True,
        visible=visible,
    )
    gaps = []
    groups = agent["portrait"]["groups"]
    for group, keys in groups.items():
        for key in keys:
            if out[group][key] is None:
                gaps.append(f"{group}.{key}")
    out["gaps"] = gaps
    return out


def slots_valid(snapshot: dict[str, Any], *, agent: dict[str, Any], required: list[str]) -> bool:
    evidence_required = set(agent["portrait"].get("evidence_required") or [])
    evidence_set_id = set(agent["portrait"].get("evidence_set_id") or [])
    for dotted in required:
        if slot_empty(snapshot, dotted):
            return False
        if is_host_skip(slot_text(snapshot, dotted), agent):
            continue
        val = slot_value(snapshot, dotted)
        ids = val.get("evidence_ids") or [] if isinstance(val, dict) else []
        if dotted in evidence_required:
            if not ids:
                return False
        if dotted in evidence_set_id:
            if not any(is_set_id(str(x)) for x in ids):
                return False
        if dotted == "clinical.frontier":
            text = slot_text(snapshot, dotted)
            if text and not frontier_ok(text, loop_lang(agent)):
                return False
    return True


def chain_complete(
    *,
    agent: dict[str, Any],
    chain: str,
    snapshot: dict[str, Any],
    drug_on: bool = False,
    fill_mode: str = "comprehensive",
    one_slot: bool = False,
) -> bool:
    required = required_names(
        agent, chain, snapshot, drug_on=drug_on, fill_mode=fill_mode, one_slot=one_slot
    )
    current, _ = current_and_next(
        agent["thinking_guide"],
        chain,
        snapshot,
        required=required,
        turn_cap=turn_cap_text(agent),
        drug_on=drug_on,
        fill_mode=fill_mode,
        one_slot=one_slot,
    )
    return current is None


_REVISION_KEYS = ("slot", "text", "evidence_ids", "reason", "confidence")


def visible_evidence_ids(*buckets: dict[str, list[dict[str, Any]]] | None) -> set[str]:
    """本轮可见召回里的 text_id、set_id 和 hang 的 unit_id。"""
    found: set[str] = set()
    for bucket in buckets:
        for rows in (bucket or {}).values():
            for rec in rows or []:
                if not isinstance(rec, dict):
                    continue
                for key in ("text_id", "set_id"):
                    val = str(rec.get(key) or "").strip()
                    if val:
                        found.add(val)
                hang = rec.get("hang") or {}
                for node in hang.get("chain") or []:
                    uid = str((node or {}).get("unit_id") or "").strip()
                    if uid:
                        found.add(uid)
    return found


def review_patch_only(patch: dict[str, Any] | None) -> str:
    """自我审查的 portrait_patch 只能写审查结论。返回结论文本，不合格返回空串。"""
    if not isinstance(patch, dict):
        return ""
    for group, slots in patch.items():
        if group != "summary" or not isinstance(slots, dict):
            return ""
        if set(slots) - {"self_review"}:
            return ""
    raw = (patch.get("summary") or {}).get("self_review")
    if not isinstance(raw, dict):
        return ""
    return str(raw.get("text") or "").strip()


def check_revisions(
    raw: Any,
    *,
    allowed: list[str],
    visible: set[str],
    agent: dict[str, Any],
) -> tuple[list[dict[str, Any]] | None, str]:
    """整份校验。不合格时不返回部分条目。"""
    if not isinstance(raw, list):
        return None, "revisions 必须是数组"
    allowed_set = set(allowed)
    evidence_required = set(agent["portrait"].get("evidence_required") or [])
    evidence_set_id = set(agent["portrait"].get("evidence_set_id") or [])
    rows: list[dict[str, Any]] = []
    for index, item in enumerate(raw, 1):
        if not isinstance(item, dict):
            return None, f"第{index}条不是对象"
        missing = [key for key in _REVISION_KEYS if key not in item]
        if missing:
            return None, f"第{index}条缺少{','.join(missing)}"
        slot = str(item.get("slot") or "").strip()
        if slot not in allowed_set:
            return None, f"第{index}条槽名 {slot} 不在可改名单"
        text = str(item.get("text") or "").strip()
        if not text:
            return None, f"第{index}条改写正文为空"
        reason = str(item.get("reason") or "").strip()
        if not reason:
            return None, f"第{index}条缺少理由"
        conf = item.get("confidence")
        if isinstance(conf, bool) or not isinstance(conf, (int, float)):
            return None, f"第{index}条置信度必须是 0 到 1 的数字"
        conf_val = float(conf)
        if conf_val < 0 or conf_val > 1:
            return None, f"第{index}条置信度必须在 0 到 1 之间"
        ids = item.get("evidence_ids")
        if not isinstance(ids, list) or not all(isinstance(one, str) and str(one).strip() for one in ids):
            return None, f"第{index}条 evidence_ids 必须是字符串列表"
        id_list = [str(one).strip() for one in ids]
        host_skip = is_host_skip(text, agent)
        if slot in evidence_required and not id_list and not host_skip:
            return None, f"第{index}条缺少证据编号"
        if slot in evidence_set_id and not host_skip and not any(is_set_id(one) for one in id_list):
            return None, f"第{index}条证据编号不是说明书 set_id"
        unknown = [one for one in id_list if one not in visible]
        if unknown:
            return None, f"第{index}条证据编号不在本轮召回:{','.join(unknown)}"
        rows.append(
            {
                "slot": slot,
                "text": text,
                "evidence_ids": id_list,
                "reason": reason,
                "confidence": conf_val,
            }
        )
    return rows, ""


def apply_revision_rows(
    snapshot: dict[str, Any],
    rows: list[dict[str, Any]],
    *,
    threshold: float,
) -> tuple[dict[str, Any], list[dict[str, Any]], list[dict[str, Any]]]:
    """达标条目写入单态。低于门槛的条目留在原槽。"""
    adopted: list[dict[str, Any]] = []
    skipped: list[dict[str, Any]] = []
    out = {key: dict(val) if isinstance(val, dict) else val for key, val in snapshot.items() if key != "gaps"}
    for row in rows:
        if float(row["confidence"]) < float(threshold):
            skipped.append(row)
            continue
        group, _, key = str(row["slot"]).partition(".")
        block = dict(out.get(group) or {})
        block[key] = {"text": row["text"], "evidence_ids": list(row["evidence_ids"])}
        out[group] = block
        adopted.append(row)
    if "gaps" in snapshot:
        out["gaps"] = list(snapshot.get("gaps") or [])
    return out, adopted, skipped


def run_thought_chain(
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
    from tools.agent.thought_chain.graph import run_graph

    return run_graph(
        query=query,
        intent=intent,
        chain_id=chain_id,
        patient_path=patient_path,
        patient=patient,
        snapshot=snapshot,
        opening_recall=opening_recall,
        appended_recall=appended_recall,
        recall_bucket=recall_bucket,
        host_note=host_note,
        skip_drug=skip_drug,
        search_query=search_query,
        plan_collections=plan_collections,
        prompt_kind=prompt_kind,
        fill_mode=fill_mode,
        repo=repo,
        complete_fn=complete_fn,
        max_step=max_step,
        session=session,
        tracer=tracer,
        disclose=disclose,
        chain=chain,
        reasoning_effort=reasoning_effort,
        enable_thinking=enable_thinking,
        answer_lang=answer_lang,
    )
