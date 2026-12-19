"""思考链召回块：按 corpus_id 收命中。开场冻结，追加只往后涨。"""
from __future__ import annotations

import json
from typing import Any

from tools.agent.thought_chain.i18n import clip_tool, t
from tools.agent.thought_chain.tools import clip_hit_text
from tools.wiki.hang import slim_hang_chain

# 命中正文进召回块的工具。catalog / disclose 仍走本轮事件，不进召回。
RECALL_TOOLS = frozenset(
    {
        "retrieve",
        "retrieve_sparse",
        "retrieve_dense",
        "wiki_assemble",
        "wiki_hang",
        "lookup_text",
        "fetch_safety",
    }
)
RETRIEVE_TOOLS = frozenset({"retrieve", "retrieve_sparse", "retrieve_dense"})


def _candidate_lines(rows: list[dict[str, Any]], query: str) -> str:
    """同名单方排在前面，组内按版本日期从新到旧。每行一个完整 set_id。"""
    needle = query.casefold()

    def same_name(row: dict[str, Any]) -> bool:
        return str(row.get("drug_name") or "").casefold() == needle

    def newest(row: dict[str, Any]) -> str:
        return str(row.get("version_date") or "")

    same = [row for row in rows if same_name(row)]
    other = [row for row in rows if not same_name(row)]
    same.sort(key=newest, reverse=True)
    other.sort(key=newest, reverse=True)
    ordered = same + other
    return "\n".join(
        f"{row.get('set_id')}  {row.get('drug_name')}  {row.get('version_date')}"
        for row in ordered
    )


def delta_ids(delta: dict[str, list[dict[str, Any]]]) -> str:
    """本轮新增记录的可抄 id，药品安全优先使用 set_id。"""
    ids: list[str] = []
    for rows in delta.values():
        for rec in rows or []:
            sid = str(rec.get("set_id") or "").strip()
            tid = str(rec.get("text_id") or "").strip()
            ids.append(sid or tid)
    return "、".join(x for x in ids if x)


def tool_observation(
    lang: str,
    name: str,
    result: Any,
    added: int,
    delta: dict[str, list[dict[str, Any]]],
    tool_chars: int,
) -> str:
    """full 与会话 rethink 共用工具事件；召回正文由 appended_recall 承载。"""
    if isinstance(result, dict) and result.get("error"):
        if name == "fetch_safety" and result.get("candidates"):
            query = str(result.get("aligned") or result.get("query") or "")
            return clip_tool(
                t(
                    lang,
                    "safety_candidates",
                    query=query,
                    lines=_candidate_lines(result.get("candidates") or [], query),
                ),
                tool_chars,
                lang,
            )
        return clip_tool(json.dumps(result, ensure_ascii=False), tool_chars, lang)
    if name == "fetch_safety" and isinstance(result, dict):
        set_id = str(result.get("set_id") or "").strip()
        if set_id:
            return t(
                lang,
                "recall_safety",
                set_id=set_id,
                drug=str(result.get("drug_name") or ""),
            )
    if added:
        return t(lang, "recall_appended", n=added, ids=delta_ids(delta))
    if name in RECALL_TOOLS:
        return t(lang, "recall_dup")
    return clip_tool(
        result if isinstance(result, str) else json.dumps(result, ensure_ascii=False),
        tool_chars,
        lang,
    )


def hang_view(row: dict[str, Any]) -> dict[str, Any]:
    """挂链只留可抄的 unit_id / 标题，不含摘要和正文。"""
    pack = row.get("hang") if isinstance(row.get("hang"), dict) else {}
    chain = slim_hang_chain((pack or {}).get("chain") or [])
    if not chain:
        uid = str(row.get("unit_id") or "").strip()
        if uid:
            chain = [
                {
                    "unit_id": uid,
                    "unit_level": row.get("unit_level"),
                    "unit_title": str(
                        row.get("chunk_title") or row.get("unit_title") or ""
                    ),
                }
            ]
    return {"chain": chain}


def leaf_unit_id(record: dict[str, Any]) -> str:
    chain = ((record.get("hang") or {}).get("chain")) or []
    if not chain:
        return ""
    return str(chain[-1].get("unit_id") or "").strip()


def corpus_of(row: dict[str, Any]) -> str:
    cid = str(row.get("corpus_id") or "").strip()
    if cid:
        return cid
    uid = str(row.get("unit_id") or "").strip()
    if uid:
        return uid.split(":", 1)[0]
    chain = ((row.get("hang") or {}).get("chain")) or []
    if chain:
        return str(chain[0].get("unit_id") or "").split(":", 1)[0]
    return ""


def make_record(row: dict[str, Any], hit_chars: int) -> dict[str, Any]:
    content = str(
        row.get("text") or row.get("retrieval_text") or row.get("content") or ""
    )
    return {
        "text_id": str(row.get("text_id") or "").strip(),
        "hang": hang_view(row),
        "vector_id": str(row.get("vector_id") or ""),
        "content": clip_hit_text(content, hit_chars),
    }


def hits_to_recall(
    hits: dict[str, list[dict]],
    hits_n: int,
    hit_chars: int,
) -> dict[str, list[dict[str, Any]]]:
    """collection 分组命中 → 按 corpus_id 收成召回块。开场与 retrieve 共用。"""
    recall: dict[str, list[dict[str, Any]]] = {}
    seen: set[str] = set()
    for name, rows in hits.items():
        if name == "error" or not isinstance(rows, list):
            continue
        for row in (rows or [])[:hits_n]:
            if not isinstance(row, dict):
                continue
            rec = make_record(row, hit_chars)
            cid = corpus_of(row)
            tid = rec["text_id"]
            if not cid or not tid or tid in seen:
                continue
            seen.add(tid)
            recall.setdefault(cid, []).append(rec)
    return recall


def dumps_recall(recall: dict[str, list[dict[str, Any]]] | None) -> str:
    return json.dumps(recall or {}, ensure_ascii=False)


def history_notice(lang: str, opening: dict | None) -> str:
    if any(r.get("history_only") is True for rows in (opening or {}).values() for r in rows or []):
        return t(lang, "history_only")
    return ""


def hang_index(
    opening: dict[str, list[dict[str, Any]]] | None,
    appended: dict[str, list[dict[str, Any]]] | None,
    *,
    books: int,
) -> list[dict[str, str]]:
    """本轮书目：按 corpus_id 去重投影叶/父 unit_id。只读，不改召回块里的多条正文。跳过 L2。"""
    order: list[str] = []
    best: dict[str, list[dict[str, Any]]] = {}
    for bucket in (opening or {}, appended or {}):
        for cid, rows in bucket.items():
            key = str(cid)
            if not key or key.startswith("L2-SPL-"):
                continue
            for rec in rows or []:
                chain = ((rec.get("hang") or {}).get("chain")) or []
                if not chain:
                    continue
                if key not in best:
                    order.append(key)
                    best[key] = chain
                elif len(chain) > len(best[key]):
                    best[key] = chain
    out: list[dict[str, str]] = []
    for key in order[:books]:
        chain = best[key]
        leaf = chain[-1]
        parent = chain[-2] if len(chain) >= 2 else chain[0]
        leaf_id = str(leaf.get("unit_id") or "").strip()
        if not leaf_id:
            continue
        out.append(
            {
                "corpus_id": key,
                "leaf_title": str(leaf.get("unit_title") or "").strip(),
                "leaf_unit_id": leaf_id,
                "parent_unit_id": str(parent.get("unit_id") or "").strip() or leaf_id,
            }
        )
    return out


def seen_keys(
    opening: dict[str, list[dict[str, Any]]],
    appended: dict[str, list[dict[str, Any]]],
) -> tuple[set[str], set[tuple[str, str]]]:
    """text_id 全局去重；(corpus_id, 叶 unit_id) 给 retrieve 防同节再堆。"""
    text_ids: set[str] = set()
    units: set[tuple[str, str]] = set()
    for bucket in (opening, appended):
        for cid, rows in bucket.items():
            for rec in rows:
                tid = str(rec.get("text_id") or "").strip()
                if tid:
                    text_ids.add(tid)
                uid = leaf_unit_id(rec)
                if uid:
                    units.add((str(cid), uid))
    return text_ids, units


def merge_records(
    opening: dict[str, list[dict[str, Any]]],
    appended: dict[str, list[dict[str, Any]]],
    incoming: list[tuple[str, dict[str, Any], bool]],
) -> tuple[dict[str, list[dict[str, Any]]], int, dict[str, list[dict[str, Any]]]]:
    """incoming=(corpus_id, record, skip_if_unit_seen)。不改 opening。第三项是本轮新进的条目。"""
    out: dict[str, list[dict[str, Any]]] = {k: list(v) for k, v in appended.items()}
    text_ids, units = seen_keys(opening, out)
    added = 0
    delta: dict[str, list[dict[str, Any]]] = {}
    for cid, rec, skip_unit in incoming:
        tid = str(rec.get("text_id") or "").strip()
        uid = leaf_unit_id(rec)
        if not cid or not tid or tid in text_ids:
            continue
        if skip_unit and uid and (cid, uid) in units:
            continue
        out.setdefault(cid, []).append(rec)
        delta.setdefault(cid, []).append(rec)
        text_ids.add(tid)
        if uid:
            units.add((cid, uid))
        added += 1
    return out, added, delta


def fold_opening(
    opening: dict[str, list[dict[str, Any]]],
    appended: dict[str, list[dict[str, Any]]],
    incoming: list[tuple[str, dict[str, Any], bool]],
) -> dict[str, list[dict[str, Any]]]:
    """会话延展进补充链之前用。不要改本文件里链内 merge_records 的语义。

    旧开场 + 旧追加 + 本轮新命中，按 text_id 收成一份新开场。
    调用方自己把 appended_recall 置成 {}。
    incoming 与 merge_records 相同：(corpus_id, record, skip_if_unit_seen)。
    实现时复用 seen_keys / merge_records，不要另写一套去重。
    """
    seed = {k: list(v) for k, v in opening.items()}
    for cid, rows in appended.items():
        seed.setdefault(cid, []).extend(rows)
    out, _, _ = merge_records({}, seed, incoming)
    return out


def records_from_result(
    name: str,
    result: Any,
    *,
    hit_chars: int,
    safety_section_chars: int,
    section_types: list[str],
) -> list[tuple[str, dict[str, Any], bool]]:
    """从工具结构化返回抽出待追加记录。error / 多候选不进召回。"""
    if name not in RECALL_TOOLS:
        return []
    if isinstance(result, dict) and (result.get("error") or result.get("candidates")):
        return []
    if name in RETRIEVE_TOOLS:
        if not isinstance(result, dict):
            return []
        out: list[tuple[str, dict[str, Any], bool]] = []
        for coll, rows in result.items():
            if coll == "error" or not isinstance(rows, list):
                continue
            for row in rows:
                if not isinstance(row, dict):
                    continue
                cid = corpus_of(row)
                rec = make_record(row, hit_chars)
                if cid and rec["text_id"]:
                    # retrieve 同叶已在开场出现过则跳过，避免同节再堆
                    out.append((cid, rec, True))
        return out
    if name == "wiki_assemble":
        if not isinstance(result, dict):
            return []
        texts = result.get("texts") or []
        if not texts:
            return []
        cid = corpus_of(result)
        hang = hang_view(result)
        out = []
        for row in texts:
            if not isinstance(row, dict):
                continue
            item = dict(row)
            item["hang"] = hang
            item["corpus_id"] = cid
            rec = make_record(item, hit_chars)
            if cid and rec["text_id"]:
                # assemble 就是为了补全该节未出现的 text_id，同叶不跳
                out.append((cid, rec, False))
        return out
    if name == "wiki_hang":
        packs = result if isinstance(result, list) else []
        out = []
        for pack in packs:
            if not isinstance(pack, dict):
                continue
            chain = pack.get("chain") or []
            cid = ""
            if chain:
                cid = str(chain[0].get("unit_id") or "").split(":", 1)[0]
            hang = {"chain": slim_hang_chain(chain)}
            for row in pack.get("texts") or []:
                if not isinstance(row, dict):
                    continue
                item = dict(row)
                item["hang"] = hang
                item["corpus_id"] = cid
                rec = make_record(item, hit_chars)
                if cid and rec["text_id"]:
                    out.append((cid, rec, False))
        return out
    if name == "lookup_text":
        rows = result if isinstance(result, list) else []
        out = []
        for row in rows:
            if not isinstance(row, dict):
                continue
            rec = make_record(row, hit_chars)
            cid = corpus_of(row)
            if cid and rec["text_id"]:
                out.append((cid, rec, False))
        return out
    if name == "fetch_safety":
        if not isinstance(result, dict):
            return []
        set_id = str(result.get("set_id") or "").strip()
        if not set_id:
            return []
        sections: dict[str, Any] = {}
        for key in section_types:
            rec = result.get(key)
            if not isinstance(rec, dict):
                continue
            sections[key] = {
                "status": rec.get("status"),
                "text": clip_hit_text(str(rec.get("text") or ""), safety_section_chars),
            }
        if not sections:
            return []
        cid = f"L2-SPL-{set_id}"
        record = {
            "text_id": set_id,
            "set_id": set_id,
            "hang": {
                "chain": [
                    {
                        "unit_id": set_id,
                        "unit_level": None,
                        "unit_title": str(result.get("drug_name") or ""),
                    }
                ]
            },
            "vector_id": "",
            "content": json.dumps(sections, ensure_ascii=False),
        }
        if type(result.get("year")) is int:
            record["year"] = result["year"]
        return [(cid, record, True)]
    return []
