"""从 A11 的 heading / body / table 建 wiki 树，并按层窗口打包 text_chunk。

长度与分层见 0005 §4：L1/L4 为 500 / 600–800 / 800；L5/L6「摘要」整段、其余叶内 1200；共享约 100。
heading 只提供叶子边界和标题，不单独成检索块。
c2v：叶子标题命中 rag_config.chunking.exclude_leaf_titles 则不产 text_chunk，wiki 节点仍保留。
"""
from __future__ import annotations

import hashlib
import re
from functools import lru_cache
from pathlib import Path

import yaml

from tools.vector.pack import (
    PROFILE_L1_L4,
    PROFILE_L5_L6,
    PackProfile,
    pack_leaf_segments,
)

_ROOT = Path(__file__).resolve().parents[2]

_HASH = re.compile(r"^(#{1,6})\s+(\S.*?)\s*$")
# 真章抬升：Chapter/CHAPTER/Part/Unit + 数字，或第N章/篇。节是小节，不抬 chapter。
_CHAPTER = re.compile(
    r"^(?:Chapter|CHAPTER|Part|Unit)\s+\d+\b"
    r"|^第[0-9一二三四五六七八九十百]+[章篇]"
)
# 目录短标题（H2+）：CHAPTER N / Unit / Part / Title Case Chapter / 第N篇
_TOC_LABEL = re.compile(
    r"^(?:Chapter|CHAPTER|Part|PART|Unit|UNIT)\s+\d+\b(.*)$"
    r"|^第[0-9一二三四五六七八九十百]+([章篇])(.*)$"
)
_TRAILING_PAGE = re.compile(r"\s\d+$")
_TOC_GROUP = re.compile(r"^(?:Part|PART|Unit|UNIT)\s+\d+")
_TOC_CHAPTER_TITLECASE = re.compile(r"^Chapter\s+\d+")
_TOC_ZHANG_PIAN = re.compile(r"^第[0-9一二三四五六七八九十百]+[章篇]")
_NUM3 = re.compile(r"^\d+\.\d+\.\d+")
_NUM2 = re.compile(r"^\d+\.\d+")
_NUM1 = re.compile(r"^\d+\.\s")
# L5/L6 上层结构标题（不作检索叶本身；其下内容/子标题才是）
_L56_STRUCT = re.compile(r"^(?:摘要|正文)\s*$")

_LEVELS = {
    3: ("document", "chapter", "section"),
    4: ("document", "chapter", "section", "subsection"),
}
_RANK = {"document": 0, "chapter": 1, "section": 2, "subsection": 3}


@lru_cache(maxsize=1)
def exclude_leaf_titles() -> frozenset[str]:
    """rag_config.chunking.exclude_leaf_titles，已 casefold。"""
    data = yaml.safe_load((_ROOT / "rag_config.yaml").read_text(encoding="utf-8"))
    chunking = data["chunking"]
    if not isinstance(chunking, dict):
        raise ValueError("rag_config.chunking 必须是映射，且含 exclude_leaf_titles")
    return frozenset(t.strip().casefold() for t in chunking["exclude_leaf_titles"])


def exclude_leaf_from_retrieval(title: str) -> bool:
    """叶子标题整行命中则不产 text_chunk。"""
    return title.strip().casefold() in exclude_leaf_titles()


def content_hash(text: str) -> str:
    """正文哈希。不含前置标题。"""
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def text_id(corpus_id: str, unit_id: str, chunk_index: int, digest: str) -> str:
    """sha1(corpus_id + unit_id + chunk_index + content_hash)。"""
    raw = f"{corpus_id}{unit_id}{chunk_index}{digest}"
    return hashlib.sha1(raw.encode("utf-8")).hexdigest()


def retrieval_text(chunk: dict) -> str:
    """检索文本 = 叶子标题换行后接原文。行号仍指向原文。"""
    title = chunk.get("chunk_title") or ""
    body = chunk["text"]
    if title:
        return title + "\n" + body
    return body


def heading_title(raw: str) -> str:
    matched = _HASH.match(raw.strip())
    if matched:
        return matched.group(2).strip()
    return raw.strip()


def _hash_count(raw: str) -> int | None:
    matched = _HASH.match(raw.strip())
    if matched:
        return len(matched.group(1))
    return None


def is_toc_chapter_stub(title: str, hash_count: int | None) -> bool:
    """目录短标题（H2+）不抬 chapter。

    与 ## CHAPTER N 同类：Unit/UNIT/Part/PART、Title Case Chapter N、第N章/篇；
    无 # 的目录行（A11 标 heading）同样不抬。CHAPTER 仍只在无章名或章名后仅页码时算目录。
    H1 真章不走这条。
    """
    if hash_count is not None and hash_count < 2:
        return False
    head = title.strip()
    matched = _TOC_LABEL.match(head)
    if not matched:
        return False
    # 无 #：目录裸行，即使带章名也不抬（CHAPTER 4. CARBOHYDRATES）
    if hash_count is None:
        return True
    if _TOC_GROUP.match(head) or _TOC_CHAPTER_TITLECASE.match(head) or _TOC_ZHANG_PIAN.match(head):
        return True
    rest = matched.group(1)
    if rest is None:
        rest = matched.group(3) or ""
    rest = rest.strip()
    if rest == "" or rest.isdigit():
        return True
    return bool(_TRAILING_PAGE.search(rest))


def heading_level_name(raw: str, depth: int, *, profile: str = "l1_l4") -> str:
    """标题行落到 chapter / section / subsection。3 层不产生 subsection。"""
    title = heading_title(raw)
    hashes = _hash_count(raw)
    # L5/L6：「摘要」「正文」抬到 chapter，其子标题落 section
    if profile == "l5_l6" and _L56_STRUCT.match(title):
        return "chapter"
    # 目录 ## CHAPTER N 不抬 chapter，按 # 个数走（H2=section）
    if _CHAPTER.match(title) and not is_toc_chapter_stub(title, hashes):
        return "chapter"
    if hashes is not None:
        if hashes <= 1:
            return "chapter"
        if hashes == 2:
            return "section"
        return "subsection" if depth == 4 else "section"
    if _NUM3.match(title):
        return "subsection" if depth == 4 else "section"
    if _NUM2.match(title):
        return "section"
    if _NUM1.match(title):
        return "chapter"
    # L5/L6 正文下的裸标题（Introduction 等）作 section
    if profile == "l5_l6":
        return "section"
    return "section"


def build_structure(
    corpus_id: str,
    lines: list[str],
    blocks: list[dict],
    depth: int = 4,
    *,
    profile: str | PackProfile = "l1_l4",
) -> dict:
    """返回 chunks 与 units。同一输入重跑结果相同。"""
    if depth not in _LEVELS:
        raise ValueError(f"depth 只能是 3 或 4，收到 {depth}")
    if not corpus_id:
        raise ValueError("corpus_id 为空")
    if isinstance(profile, PackProfile):
        pack_profile = profile
        profile_name = profile.name
    else:
        profile_name = profile
        pack_profile = PROFILE_L5_L6 if profile_name == "l5_l6" else PROFILE_L1_L4

    document = _new_node(corpus_id, "document", "", None, None, 1)
    stack = [document]
    # 按叶收集 (node, block)
    pending: list[tuple[dict, dict]] = []
    for block in sorted(blocks, key=lambda item: (item["line_start"], item["line_end"])):
        kind = block["content_type"]
        if kind == "heading":
            _open_heading(stack, lines, block, depth, corpus_id, profile_name)
        elif kind in ("body", "table"):
            pending.append((stack[-1], block))
    chunks = _number_chunks(corpus_id, lines, pending, pack_profile)
    _fill_members(document)
    return {
        "chunks": chunks,
        "units": _emit_units(document, profile_name),
    }


def _new_node(unit_id, level_name, title, parent, ordinal, line_no):
    return {
        "unit_id": unit_id,
        "unit_level_name": level_name,
        "unit_title": title,
        "parent_unit_id": None if parent is None else parent["unit_id"],
        "_parent": parent,
        "_ordinal": ordinal,
        "_line": line_no,
        "child_nodes": [],
        "chunks": [],
        "member_text_ids": [],
    }


def _open_heading(stack, lines, block, depth, corpus_id, profile_name):
    start = block["line_start"]
    raw = lines[start - 1]
    title = heading_title(raw)
    requested = heading_level_name(raw, depth, profile=profile_name)
    toc_stub = is_toc_chapter_stub(title, _hash_count(raw))
    order = _LEVELS[depth]
    if requested not in order:
        requested = order[-1]
    while True:
        parent = stack[-1]
        parent_rank = _RANK[parent["unit_level_name"]]
        req_rank = _RANK[requested]
        if req_rank > parent_rank:
            # 目录短标题允许挂在 document 下当 section，不填成 chapter
            if req_rank > parent_rank + 1 and not toc_stub:
                requested = order[parent_rank + 1]
            break
        if parent["unit_level_name"] == "document":
            if not toc_stub:
                requested = "chapter"
            break
        stack.pop()
    parent = stack[-1]
    ordinal_n = len(parent["child_nodes"]) + 1
    if parent["_ordinal"] is None:
        ordinal = str(ordinal_n)
    else:
        ordinal = parent["_ordinal"] + "." + str(ordinal_n)
    node = _new_node(
        f"{corpus_id}:{ordinal}",
        requested,
        heading_title(raw),
        parent,
        ordinal,
        start,
    )
    parent["child_nodes"].append(node)
    stack.append(node)


def _span(lines: list[str], start: int, end: int) -> str:
    if start < 1 or end < start or end > len(lines):
        raise ValueError(f"行号越界: {start}-{end}")
    return "\n".join(lines[start - 1:end])


def _ancestor_ids(node: dict) -> list[str]:
    chain = []
    current = node["_parent"]
    while current is not None:
        chain.append(current["unit_id"])
        current = current["_parent"]
    chain.reverse()
    return chain


def _named_title(node: dict, level_name: str) -> str:
    current = node
    while current is not None:
        if current["unit_level_name"] == level_name:
            return current["unit_title"]
        current = current["_parent"]
    return ""


def _number_chunks(
    corpus_id: str,
    lines: list[str],
    pending: list[tuple[dict, dict]],
    profile: PackProfile,
) -> list[dict]:
    """按叶分组后打包，再统一编号 chunk_index。"""
    # 保序：按 pending 出现顺序聚叶
    order: list[dict] = []
    by_leaf: dict[str, list[tuple[dict, dict]]] = {}
    for leaf, block in pending:
        uid = leaf["unit_id"]
        if uid not in by_leaf:
            order.append(leaf)
            by_leaf[uid] = []
        by_leaf[uid].append((leaf, block))

    chunks: list[dict] = []
    index = 0
    for leaf in order:
        if exclude_leaf_from_retrieval(leaf["unit_title"]):
            continue
        segments = []
        for _, block in by_leaf[leaf["unit_id"]]:
            body = _span(lines, block["line_start"], block["line_end"])
            segments.append(
                (body, block["line_start"], block["line_end"], block["content_type"])
            )
        never = leaf["unit_title"] == "摘要" and profile.name == "l5_l6"
        packed = pack_leaf_segments(segments, profile, never_split=never)
        for span in packed:
            index += 1
            digest = content_hash(span.text)
            chunk = {
                "record_type": "text_chunk",
                "corpus_id": corpus_id,
                "text_id": text_id(corpus_id, leaf["unit_id"], index, digest),
                "unit_id": leaf["unit_id"],
                "ancestor_unit_ids": _ancestor_ids(leaf),
                "chunk_index": index,
                "line_start": span.line_start,
                "line_end": span.line_end,
                "content_hash": digest,
                "chunk_title": leaf["unit_title"],
                "chapter": _named_title(leaf, "chapter"),
                "section": _named_title(leaf, "section"),
                "content_type": span.content_type,
                "text": span.text,
            }
            leaf["chunks"].append(chunk)
            chunks.append(chunk)
    return chunks


def _fill_members(node: dict) -> list[str]:
    found = [chunk["text_id"] for chunk in node["chunks"]]
    for child in node["child_nodes"]:
        found.extend(_fill_members(child))
    node["member_text_ids"] = found
    return found


def _unit_path(node: dict) -> list[str]:
    chain = _ancestor_ids(node)
    chain.append(node["unit_id"])
    return chain


def _title_path(node: dict) -> list[str]:
    titles = []
    current = node
    while current is not None:
        titles.append(current["unit_title"])
        current = current["_parent"]
    titles.reverse()
    return titles


def _emit_units(node: dict, profile_name: str) -> list[dict]:
    # 摘要槽：本轮不调模型，一律 none；接口字段先落齐
    row = {
        "record_type": "knowledge_unit",
        "unit_id": node["unit_id"],
        "parent_unit_id": node["parent_unit_id"],
        "unit_level_name": node["unit_level_name"],
        "unit_level": _RANK[node["unit_level_name"]],
        "unit_title": node["unit_title"],
        "unit_path": _unit_path(node),
        "unit_title_path": _title_path(node),
        "ancestor_unit_ids": _ancestor_ids(node),
        "child_unit_ids": [child["unit_id"] for child in node["child_nodes"]],
        "member_text_ids": list(node["member_text_ids"]),
        "unit_abstract": "",
        "abstract_source": "none",
    }
    rows = [row]
    for child in node["child_nodes"]:
        rows.extend(_emit_units(child, profile_name))
    return rows
