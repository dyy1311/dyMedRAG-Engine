"""变更链。只对照固定档案和指定的个人画像，按健康档案槽位返回条目。不写文件。"""
from __future__ import annotations

import json
from typing import Any, Callable

from tools.agent.health.archive import ArchiveError, change_slots
from tools.agent.session.diagnostics import ExecutorCall
from tools.agent.thought_chain.config import load_agent, loop_int

# 个人画像里送给变更链的组。drug_mention 与医学链各组不在这里。
_PORTRAIT_GROUPS = (
    "presentation",
    "treatment",
    "investigation_view",
    "history_view",
    "diagnosis",
)


def run_archive_change(
    archive: dict[str, Any],
    portrait: dict[str, Any],
    *,
    answer_lang: str,
    complete_fn: Callable[..., str],
    repo=None,
) -> list[dict[str, str]]:
    """宿主调用。只对照个人画像和固定档案。空数组表示档案不用改。"""
    agent = load_agent(repo=repo)
    cap = loop_int(agent, "archive_change_max_step")
    slots = change_slots(archive, answer_lang)
    allowed = {row["label"]: row["key"] for row in slots}
    current = {row["label"]: row["value"] for row in slots}
    logs = {row["label"] for row in slots if row["kind"] == "log"}
    messages = [
        {"role": "system", "content": _system(answer_lang)},
        {"role": "user", "content": _user_prompt(portrait, answer_lang, slots, agent)},
    ]
    last = ""
    for _round in range(cap):
        record = ExecutorCall("archive")
        raw = record.invoke(
            complete_fn, messages,
            slot="llm_archive_change",
            output_schema={"type": "object"},
            repo=repo,
        )
        items, error = _check_items(str(raw or ""), allowed, answer_lang, current, logs)
        record.checked(error)
        if error is None:
            return items
        last = error
        messages.append({"role": "assistant", "content": str(raw or "")})
        messages.append({"role": "user", "content": _reject(error, allowed, answer_lang)})
    raise ArchiveError(f"变更链超过 {cap} 轮仍未通过：{last}")


def run_model_archive_change(
    archive: dict[str, Any],
    portrait: dict[str, Any],
    *,
    query: str,
    points: str,
    answer_lang: str,
    complete_fn: Callable[..., str],
    repo=None,
) -> tuple[str, list[dict[str, str]]]:
    """模型自主调用。query 由宿主传入。返回 (处理结果, 条目)。

    keep 表示档案不变，dropped 表示丢失要点，items 表示生成提案。
    """
    agent = load_agent(repo=repo)
    cap = loop_int(agent, "archive_change_max_step")
    slots = change_slots(archive, answer_lang)
    allowed = {row["label"]: row["key"] for row in slots}
    current = {row["label"]: row["value"] for row in slots}
    logs = {row["label"] for row in slots if row["kind"] == "log"}
    messages = [
        {"role": "system", "content": _model_system(answer_lang)},
        {
            "role": "user",
            "content": _model_user(portrait, answer_lang, slots, agent, query, points),
        },
    ]
    last = ""
    for _round in range(cap):
        record = ExecutorCall("archive")
        raw = record.invoke(
            complete_fn, messages,
            slot="llm_archive_change",
            output_schema={"type": "object"},
            repo=repo,
        )
        mark, items, error = _check_model_items(
            str(raw or ""), allowed, answer_lang, current, logs,
        )
        record.checked(error)
        if error is None:
            if mark == "keep":
                return "keep", []
            if mark == "dropped":
                return "dropped", []
            return "items", items
        last = error
        messages.append({"role": "assistant", "content": str(raw or "")})
        messages.append({"role": "user", "content": _reject(error, allowed, answer_lang)})
    raise ArchiveError(f"变更链超过 {cap} 轮仍未通过：{last}")


def _system(lang: str) -> str:
    if lang == "en":
        return (
            "Compare the health archive with the personal portrait and list archive lines to change. Assign each new narrative fact to its most specific field only. "
            "Return one JSON object with the key items. "
            "Each item has string fields label, before, and after. "
            "label must be one of the health-archive labels, not a portrait slot name. "
            "Do not turn diagnostic reasoning into a diagnosis already given by a medical institution. "
            "Write each after as a physician writing an admission note, not as chat. "
            "For identity, examination, history, and the current illness, after is the full revised text of that field. "
            "For tests and opened trackers, after is only the new record: the item, the number, and the unit. "
            "Do not rewrite existing records, and do not turn a measurement into chat. "
            "before may be empty; the host replaces it with the text already in the archive. "
            "When nothing should change, items is an empty array."
        )
    return (
        "对照固定健康档案和个人画像，按健康档案槽位列出要改的条目。每条新增的文本事实只放在最贴切的字段，例如过敏史单列后不要再抄到既往史。"
        "只返回一个 JSON 对象，键是 items。"
        "每一项有 label、before、after，都是字符串。"
        "label 必须是给出的健康档案槽位，不能写个人画像槽名。"
        "不要把诊断槽里的推断写成医疗机构已给诊断。"
        "after 按医生书写大病历的方式写，不要用口语。"
        "身份、体格、既往、近期的 after 是该槽改写后的全文，写成病历语句。"
        "检查和已打开的追踪的 after 只写这一条新记录，写明项目、数值和单位，不要重写已有记录，也不要把数值写成聊天。"
        "before 可留空，宿主会填成档案里的原文。"
        "没有要改的条目时，items 为空数组。"
    )


def _model_system(lang: str) -> str:
    if lang == "en":
        return (
            "Compare the points and this turn's query with the health archive and the personal portrait. "
            "Return one JSON object with the key items. "
            "Write an item for every fact in the points, even when the personal portrait is empty. Preserve the original time wording without inferring waking or fasting. "
            "Each item has string fields label, before, and after. "
            "label must be one of the health-archive labels, not a portrait slot name. "
            "Do not turn diagnostic reasoning into a diagnosis already given by a medical institution. "
            "Write each after as a physician writing an admission note, not as chat. "
            "For identity, examination, history, and the current illness, after is the full revised text of that field. "
            "For tests and opened trackers, after is only the new record: the item, the number, and the unit. "
            "before may be empty; the host replaces it with the text already in the archive. "
            "When the archive already covers these facts and should stay unchanged, set items to the string keep. "
            "Do not use an empty array to mean no change. An empty array means the points were dropped."
        )
    return (
        "对照要记的要点、当轮原句、固定健康档案和个人画像，按健康档案槽位列出要改的条目。"
        "只返回一个 JSON 对象，键是 items。"
        "要点里的事实必须落成条目，个人画像是空的也要写。时间按用户原词保留，例如早上不能擅自改为晨起或空腹。"
        "每一项有 label、before、after，都是字符串。"
        "label 必须是给出的健康档案槽位，不能写个人画像槽名。"
        "不要把诊断槽里的推断写成医疗机构已给诊断。"
        "after 按医生书写大病历的方式写，不要用口语。"
        "身份、体格、既往、近期的 after 是该槽改写后的全文，写成病历语句。"
        "检查和已打开的追踪的 after 只写这一条新记录，写明项目、数值和单位。"
        "before 可留空，宿主会填成档案里的原文。"
        "档案已经覆盖这些事实、不需要改时，items 填字符串 keep。"
        "不要用空数组表示不改。空数组表示把要点丢掉了。"
    )


def _model_user(
    portrait: dict[str, Any],
    lang: str,
    slots: list[dict[str, str]],
    agent: dict[str, Any],
    query: str,
    points: str,
) -> str:
    body = _user_prompt(portrait, lang, slots, agent)
    noted = str(points or "").strip() or ("(none)" if lang == "en" else "（无）")
    sentence = str(query or "").strip() or ("(none)" if lang == "en" else "（无）")
    if lang == "en":
        return body + "\nThis turn:\n" + sentence + "\nPoints to store:\n" + noted
    return body + "\n当轮原句：\n" + sentence + "\n要记的要点：\n" + noted


def _check_model_items(
    raw: str,
    allowed: dict[str, str],
    lang: str,
    current: dict[str, str],
    logs: set[str],
) -> tuple[str | None, list[dict[str, str]], str | None]:
    try:
        loaded = json.loads(raw)
    except json.JSONDecodeError:
        return None, [], "没有返回 JSON" if lang != "en" else "The reply is not JSON"
    if not isinstance(loaded, dict) or "items" not in loaded:
        return None, [], "缺少 items" if lang != "en" else "items is missing"
    items = loaded.get("items")
    if items == "keep":
        return "keep", [], None
    if items == []:
        return "dropped", [], None
    checked, error = _check_items(raw, allowed, lang, current, logs)
    if error is not None or checked is None:
        return None, [], error or ""
    return "items", checked, None


def _user_prompt(
    portrait: dict[str, Any],
    lang: str,
    slots: list[dict[str, str]],
    agent: dict[str, Any],
) -> str:
    empty = "(empty)" if lang == "en" else "（空）"
    narrative = [f"{row['label']}：{row['value'] or empty}" for row in slots if row["kind"] == "text"]
    records = [f"{row['label']}：{row['value'] or empty}" for row in slots if row["kind"] == "log"]
    portrait_lines = _portrait_lines(portrait, agent)
    if lang == "en":
        return (
            "Smoking, alcohol use and explicit denials of these habits belong in personal history only. Reserve past history for past illness. Use one complete item per text field. Use a separate item per measurement, even for the same label. Preserve the original times and values in order, without inferring a more specific time.\n"
            "Health archive:\n" + "\n".join(narrative) + "\n"
            "Tests and opened trackers (after is one new record):\n" + "\n".join(records) + "\n"
            "Personal portrait:\n" + ("\n".join(portrait_lines) or "(empty)")
        )
    return (
        "吸烟、饮酒等生活习惯及明确否认项（如不吸烟）只归入个人史，既往史记录既往疾病。每个文本字段合并成一条完整内容。检查和追踪每次测量各写一个独立的 items 元素，同一标签可重复。保留原时段和数值，不细化时间，不把多次测量合并在一个 after 中。\n"
        "固定健康档案：\n" + "\n".join(narrative) + "\n"
        "检查和已打开的追踪（after 只写这一条新记录）：\n" + "\n".join(records) + "\n"
        "个人画像：\n" + ("\n".join(portrait_lines) or "（空）")
    )


def _portrait_lines(portrait: dict[str, Any], agent: dict[str, Any]) -> list[str]:
    groups = (agent.get("portrait") or {}).get("groups") or {}
    lines: list[str] = []
    for group in _PORTRAIT_GROUPS:
        if group not in groups:
            raise ArchiveError(f"个人画像缺 {group}")
        for key in groups[group]:
            text = _slot_text(portrait, group, str(key))
            if text:
                lines.append(f"{group}.{key}：{text}")
    return lines


def _slot_text(portrait: dict[str, Any], group: str, key: str) -> str:
    dotted = portrait.get(f"{group}.{key}")
    nested = None
    block = portrait.get(group)
    if isinstance(block, dict):
        nested = block.get(key)
    node = dotted if isinstance(dotted, dict) or isinstance(dotted, str) else nested
    if isinstance(node, dict):
        current = node.get("current")
        if isinstance(current, dict):
            return str(current.get("text") or "").strip()
        return str(node.get("text") or "").strip()
    if isinstance(node, str):
        return node.strip()
    return ""


def _check_items(
    raw: str,
    allowed: dict[str, str],
    lang: str,
    current: dict[str, str],
    logs: set[str],
) -> tuple[list[dict[str, str]] | None, str | None]:
    try:
        loaded = json.loads(raw)
    except json.JSONDecodeError:
        return None, "没有返回 JSON" if lang != "en" else "The reply is not JSON"
    rows = loaded.get("items") if isinstance(loaded, dict) else None
    if not isinstance(rows, list):
        return None, "缺少 items" if lang != "en" else "items is missing"
    items: list[dict[str, str]] = []
    text_labels: set[str] = set()
    bad: list[str] = []
    blank_logs: list[str] = []
    for row in rows:
        if not isinstance(row, dict):
            bad.append("有一项不是对象" if lang != "en" else "an item is not an object")
            continue
        label = row.get("label")
        before = row.get("before")
        after = row.get("after")
        if not all(isinstance(item, str) for item in (label, before, after)):
            bad.append("label、before、after 必须是字符串" if lang != "en" else "label, before, and after must be strings")
            continue
        if label not in allowed:
            bad.append(label or "（空标签）")
            continue
        if label not in logs:
            if label in text_labels:
                if lang == "en":
                    return None, f"Combine all changes to the text field {label} into one complete item."
                return None, f"文本字段 {label} 重复，请合并为一条完整内容。"
            text_labels.add(label)
        if label in logs and not after.strip():
            blank_logs.append(label)
            continue
        # before 以档案原文为准，不采用模型填写的旧值。
        items.append({"label": label, "before": current.get(label, ""), "after": after})
    if blank_logs:
        if lang == "en":
            return None, "These records need the item, number, and unit: " + ", ".join(blank_logs)
        return None, "这些记录要写上这一条的项目、数值和单位：" + "、".join(blank_logs)
    if bad:
        if lang == "en":
            return None, "These labels are not health-archive slots: " + ", ".join(bad)
        return None, "这些 label 不是健康档案槽位：" + "、".join(bad)
    return items, None


def _reject(error: str, allowed: dict[str, str], lang: str) -> str:
    names = "、".join(allowed) if lang != "en" else ", ".join(allowed)
    if lang == "en":
        return (
            error + "\n"
            "Fill the items again. label must be one of: " + names + ". "
            "Return only {\"items\":[{\"label\":\"...\",\"before\":\"...\",\"after\":\"...\"}]}."
        )
    return (
        error + "\n"
        "请按健康档案槽位重填。label 只能是：" + names + "。"
        "只返回 {\"items\":[{\"label\":\"...\",\"before\":\"...\",\"after\":\"...\"}]}。"
    )
