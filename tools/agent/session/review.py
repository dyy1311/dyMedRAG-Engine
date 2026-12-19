"""S2：延展进补充链之前，宿主按槽对比，不调模型。

规格 FR-3c。键名保持英文。keep 是协议字面量，不进 yaml。
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

from tools.agent.thought_chain.prompt import _is_skip, slot_text
from tools.retrieval.l2 import DrugCatalog
from tools.retrieval.terms import _is_open_generic, _is_short_generic

# 二字日常词兼药名。附近有用药字样才算，可紧挨，也可隔开一到两个字。
_AMBIGUOUS_DRUGS = (("安定", "diazepam"),)
_DRUG_CUES = ("毫克", "吃", "服", "用", "片", "药")
_CUE_GAP = 2

# 思考链里的临时个体信息。不含 mechanism / diagnosis / summary / clinical。
PORTRAIT_FACT_GROUPS = (
    "presentation",
    "treatment",
    "investigation_view",
    "history_view",
)

# 画像链 current 未变。精确匹配，禁止同义改写。
KEEP = "keep"

# 停药和开药是协议字面量，不进 yaml。换成不是停药。
_STOP_CUES = ("停了", "已停", "停用", "停掉", "stopped", "stop taking")
_START_CUE = re.compile(
    r"开始.{0,8}[吃服]|正在.{0,4}[吃服]|started taking|now taking",
    re.IGNORECASE,
)


def is_keep(text: str) -> bool:
    """current 是否为 keep。strip 后精确等于字面量。"""
    return str(text or "").strip() == KEEP


def fact_slot_names(*, repo: Path | None = None) -> list[str]:
    """四组 dotted 名，顺序跟 agent_config.portrait.groups。"""
    from tools.agent.thought_chain.config import load_agent

    groups = load_agent(repo=repo)["portrait"]["groups"]
    out: list[str] = []
    for group in PORTRAIT_FACT_GROUPS:
        for key in groups[group]:
            out.append(f"{group}.{key}")
    return out


def _cue_near(text: str, start: int, end: int) -> bool:
    """用药字样在药名前后，中间最多隔开两个字。"""
    for cue in _DRUG_CUES:
        width = len(cue)
        for gap in range(_CUE_GAP + 1):
            if text.startswith(cue, end + gap):
                return True
            left = start - gap - width
            if left >= 0 and text.startswith(cue, left) and left + width == start - gap:
                return True
    return False


def _has_short_name(text: str, name: str, eng: str, terms: list[tuple[str, str]]) -> bool:
    """二字名逐处核对。目录外的完整术语也能排除同一位置的异义词尾。"""
    longer = tuple(
        term for term, translation in terms
        if term.endswith(name) and eng.casefold() not in translation.casefold()
    )
    at = text.find(name)
    while at >= 0:
        if not text.endswith(longer, 0, at + len(name)):
            return True
        at = text.find(name, at + 1)
    return False


def query_drug_names(query: str, tables: Any, drugs: list[dict] | DrugCatalog) -> list[tuple[str, str]]:
    """问句里点到的药。返回 (中文名, 英文名)。只收说明书目录里有的药，不含疾病名。"""
    catalog = drugs.names() if isinstance(drugs, DrugCatalog) else {
        str(key).strip().casefold()
        for row in drugs
        for key in (row.get("entity_keys") or [])
        if len(str(key).strip()) >= 4
    }
    text = str(query or "")
    folded = text.casefold()
    hits: list[tuple[str, str]] = []
    seen: set[str] = set()
    pairs = list(getattr(tables, "primary", {}).items()) + list(getattr(tables, "open", {}).items())
    longer_terms = None
    for zh, en in pairs:
        name = str(zh).strip()
        eng = str(en or "").strip()
        if not name or name in seen or eng.casefold() not in catalog:
            continue
        if _is_short_generic(name, eng) or _is_open_generic(name, eng):
            continue
        if not (len(eng) >= 4 and eng.casefold() in folded):
            if len(name) < 2 or name not in text:
                continue
            if len(name) == 2:
                if longer_terms is None:
                    longer_terms = [(k, v) for k, v in pairs if len(k) > 2 and v and k in text]
                if not _has_short_name(text, name, eng, longer_terms):
                    continue
        hits.append((name, eng))
        seen.add(name)
    for name, eng in _AMBIGUOUS_DRUGS:
        if name in seen or eng.casefold() not in catalog:
            continue
        start = 0
        while True:
            at = text.find(name, start)
            if at < 0:
                break
            if _cue_near(text, at, at + len(name)):
                hits.append((name, eng))
                seen.add(name)
                break
            start = at + len(name)
    hits.sort(key=lambda item: len(item[0]), reverse=True)
    kept: list[tuple[str, str]] = []
    for name, eng in hits:
        if any(name != other and name in other for other, _eng in kept):
            continue
        kept.append((name, eng))
    return kept


def mention_text(query: str, patient: dict[str, Any], tables: Any, drugs: list[dict]) -> str:
    """问句里点到的药，加上近期用药的药名。只写药名，不含剂量。没有就写 none。"""
    names: list[str] = []
    seen: set[str] = set()
    meds = str(((patient or {}).get("current") or {}).get("recent_meds") or "")
    for part in meds.replace(";", "；").split("；"):
        line = part.strip()
        if not line:
            continue
        name = med_line_name(line)
        if not name or _is_skip(name) or name in seen:
            continue
        seen.add(name)
        names.append(name)
    for zh, _en in query_drug_names(query, tables, drugs):
        if zh in seen:
            continue
        seen.add(zh)
        names.append(zh)
    if not names:
        return "none"
    return "；".join(sorted(names))


def med_line_name(line: str) -> str:
    """近期用药一行的药名。空白、逗号、句号或括号后面是剂量和说明。"""
    text = str(line or "").strip()
    for i, ch in enumerate(text):
        if ch.isspace() or ch in "，,、。；（(;":
            return text[:i].strip()
    return text


def drug_lines(text: str) -> list[str]:
    """按中英文分号切药行。跳过词和空白不进药行。"""
    lines: list[str] = []
    for part in str(text or "").replace(";", "；").split("；"):
        item = part.strip()
        if not item or _is_skip(item):
            continue
        lines.append(item)
    return lines


def drug_line_key(line: str) -> str:
    """药行身份。去掉空白、分隔标点和括号。小数点和「已停药」留下。"""
    text = str(line or "").strip()
    stopped = "已停药" in text
    raw = "".join(text.replace("已停药", "").split())
    for pair in ("（", "）", "(", ")", "【", "】", "[", "]"):
        raw = raw.replace(pair, "")
    chars: list[str] = []
    for i, ch in enumerate(raw):
        if ch in "，。、；;：:":
            continue
        if ch in ",.":
            prev_digit = i > 0 and raw[i - 1].isdigit()
            next_digit = i + 1 < len(raw) and raw[i + 1].isdigit()
            if prev_digit and next_digit:
                chars.append(ch)
            continue
        chars.append(ch)
    key = "".join(chars)
    if stopped and key:
        key += "已停药"
    return key


def _archive_lines(meds: str) -> list[str]:
    """档案近期用药按分号切开。原行的标点和括号保留。"""
    lines: list[str] = []
    for part in str(meds or "").replace(";", "；").split("；"):
        item = part.strip()
        if item:
            lines.append(item)
    return lines


def _named_in(query: str, name: str) -> bool:
    if not name:
        return False
    return name.casefold() in str(query or "").casefold()


def _stopped(query: str, name: str) -> bool:
    """问句同时点到药名和停药，这一行才标已停药。"""
    if not _named_in(query, name):
        return False
    folded = str(query or "").casefold()
    return any(cue.casefold() in folded for cue in _STOP_CUES)


def _with_stop(line: str) -> str:
    base = line.rstrip("。").rstrip()
    if base.endswith("已停药"):
        return base
    return base + " 已停药"


def _catalog_names(query_names: list[tuple[str, str]]) -> set[str]:
    names: set[str] = set()
    for zh, en in query_names:
        if zh:
            names.add(zh.casefold())
        if en:
            names.add(en.casefold())
    return names


def repair_drug_slots(
    meds: str,
    review: str,
    mention: str,
    query: str,
    query_names: list[tuple[str, str]] | None = None,
) -> dict[str, str]:
    """宿主写入用药原行和药名。模型只提供停药或新开的一行。

    返回 review、mention、missed。missed 是还没写成一行的新药名，空字符串表示可以收下。
    """
    del mention
    catalog = _catalog_names(list(query_names or []))
    archive = _archive_lines(meds)
    archive_names = {med_line_name(line).casefold() for line in archive if med_line_name(line)}
    model_lines = [] if is_keep(review) or _is_skip(review) else drug_lines(review)
    started = _START_CUE.search(str(query or "")) is not None

    kept: list[str] = []
    for line in archive:
        name = med_line_name(line)
        kept.append(_with_stop(line) if _stopped(query, name) else line)

    added: set[str] = set()
    extras: list[str] = []
    for line in model_lines:
        name = med_line_name(line)
        folded = name.casefold()
        if not name or folded in archive_names or folded in added:
            continue
        if not started or folded not in catalog:
            continue
        added.add(folded)
        extras.append(line.strip())

    if kept or extras:
        review_text = "；".join(kept + extras)
    else:
        review_text = "none"

    mention_names: list[str] = []
    seen: set[str] = set()
    for line in archive:
        name = med_line_name(line)
        if name and name.casefold() not in seen:
            seen.add(name.casefold())
            mention_names.append(name)
    for zh, _en in list(query_names or []):
        if zh and zh.casefold() not in seen:
            seen.add(zh.casefold())
            mention_names.append(zh)
    mention_text = "；".join(mention_names) if mention_names else "none"

    missing: list[str] = []
    if started:
        written = {med_line_name(line).casefold() for line in model_lines}
        for zh, en in list(query_names or []):
            folded = zh.casefold()
            if not zh or folded in archive_names or folded in written:
                continue
            if en and en.casefold() in written:
                continue
            if not _named_in(query, zh) and not (en and _named_in(query, en)):
                continue
            missing.append(zh)
    return {"review": review_text, "mention": mention_text, "missed": "、".join(missing)}


def _drug_names(patient: dict[str, Any], portrait: dict[str, Any]) -> set[str]:
    del patient
    keys: set[str] = set()
    for line in drug_lines(slot_text(portrait, "treatment.drug_review")):
        key = drug_line_key(line)
        if key:
            keys.add(key)
    return keys


def overlay_fact_groups(
    snapshot: dict[str, Any],
    current_echo: dict[str, Any] | None,
) -> dict[str, Any]:
    """用本轮采用的四组覆盖 snapshot。机制、诊断、clinical 不动。"""
    facts = {
        name: dict((current_echo or {}).get(name) or {})
        for name in PORTRAIT_FACT_GROUPS
    }
    out = dict(snapshot)
    for name in PORTRAIT_FACT_GROUPS:
        out[name] = dict(facts[name])
    return out


def diff_for_choice(review: dict[str, Any]) -> str:
    """复写判断只看变了的个人槽和药物块。没变的个人槽不送进去。"""
    lines = ["变了的个人槽"]
    slots = ((review.get("profile") or {}).get("slots") or {})
    changed = False
    for name, row in slots.items():
        if not row.get("changed"):
            continue
        changed = True
        lines.append(str(name))
        lines.append(f"上一轮: {row.get('last') or ''}")
        lines.append(f"这一轮: {row.get('current') or ''}")
    if not changed:
        lines.append("（无）")
    drug = review.get("drug") or {}
    lines.append(f"药物 is_change={bool(drug.get('is_change'))}")
    lines.append(f"上一轮药行: {drug.get('last_echo') or ''}")
    lines.append(f"这一轮药行: {drug.get('current_echo') or ''}")
    return "\n".join(lines)


def diff_for_model(review: dict[str, Any]) -> str:
    """复写请求附上的差异。只含上一轮和这一轮，不含再上一轮。"""
    lines = ["宿主差异"]
    slots = ((review.get("profile") or {}).get("slots") or {})
    for name, row in slots.items():
        if row.get("changed"):
            lines.append(str(name))
            lines.append(f"上一轮: {row.get('last') or ''}")
            lines.append(f"这一轮: {row.get('current') or ''}")
        else:
            lines.append(f"{name}: keep")
    drug = review.get("drug") or {}
    lines.append(f"药物 is_change={bool(drug.get('is_change'))}")
    lines.append(f"上一轮药行: {drug.get('last_echo') or ''}")
    lines.append(f"这一轮药行: {drug.get('current_echo') or ''}")
    return "\n".join(lines)


def drug_caption(patient: dict[str, Any], portrait: dict[str, Any]) -> str:
    """药名短句，供轮次块披露。集合排序后用顿号连接。"""
    return "、".join(sorted(_drug_names(patient, portrait)))


def theme_review_ledger(theme: dict[str, Any]) -> dict[str, Any]:
    """把会话四组三态适配成预审读取的文本账本，不改写 theme。"""
    out: dict[str, Any] = {}
    for dotted, slot in (theme.get("slots") or {}).items():
        group = str(dotted).partition(".")[0]
        if group not in PORTRAIT_FACT_GROUPS:
            continue
        out[dotted] = {
            "text": {
                name: str((slot.get(name) or {}).get("text") or "")
                for name in ("previous", "last", "current")
            }
        }
    return out


def rethink_pre_review(
    patient: dict[str, Any],
    last_echo: dict[str, Any],
    current_echo: dict[str, Any],
    *,
    slot_ledger: dict[str, Any] | None = None,
    repo: Path | None = None,
) -> dict[str, Any]:
    """按 dotted 槽对照 previous/last/current。previous_echo 轮次列表由会话宿主另写。

    {
      "profile": {
        "patient": 长期表里的固有槽,
        "slots": {
          "presentation.accompanying_symptoms": {
            "previous": "", "last": "", "current": "keep"|新文, "changed": bool
          }
        }
      },
      "drug": {"is_change": bool, "last_echo": str, "current_echo": str}
    }

    未变槽 current 披露为 keep，不把 last 长文再抄一遍。
    drug.is_change 只比较 treatment.drug_review 的药行。
    mention.is_change 只比较 drug_mention.names 的药名集合。药物链看后者。
    不要在这里改 portrait，不要调 complete。
    """
    names = fact_slot_names(repo=repo)
    slots: dict[str, dict[str, Any]] = {}
    for dotted in names:
        last_text = slot_text(last_echo, dotted)
        current_text = slot_text(current_echo, dotted)
        previous_text = ""
        node = (slot_ledger or {}).get(dotted) or {}
        text_node = node.get("text") if isinstance(node, dict) else None
        if isinstance(text_node, dict):
            previous_text = str(text_node.get("previous") or "")
            ledger_last = str(text_node.get("last") or "")
            if ledger_last:
                last_text = ledger_last
            raw_current = str(text_node.get("current") or "").strip()
            if is_keep(raw_current):
                current_text = last_text
        changed = current_text != last_text
        slots[dotted] = {
            "previous": previous_text,
            "last": last_text,
            "current": KEEP if not changed else current_text,
            "changed": changed,
        }
    drug_last = _drug_names(patient, last_echo)
    drug_current = _drug_names(patient, current_echo)
    mention_last = _mention_names(last_echo)
    mention_current = _mention_names(current_echo)
    return {
        "profile": {
            "patient": patient,
            "slots": slots,
        },
        "drug": {
            "is_change": drug_last != drug_current,
            "last_echo": "、".join(sorted(drug_last)),
            "current_echo": "、".join(sorted(drug_current)),
        },
        "mention": {
            "is_change": mention_last != mention_current,
            "last_echo": "、".join(sorted(mention_last)),
            "current_echo": "、".join(sorted(mention_current)),
        },
    }


def _mention_names(portrait: dict[str, Any]) -> set[str]:
    """drug_mention 的药名。一行一个名字，或一行里的第一个词。"""
    names: set[str] = set()
    for line in drug_lines(slot_text(portrait, "drug_mention.names")):
        name = line.split()[0]
        if name:
            names.add(name)
    return names
