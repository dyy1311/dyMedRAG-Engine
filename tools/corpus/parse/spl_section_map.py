#!/usr/bin/env python3
"""spl_section_map.py — SPL section 映射与文本抽取的唯一共享实现。

被两个消费者共用，避免映射漂移：
  - SPL（只读枚举/覆盖率报告）
  - parse_spl_v2.py（v2 生产解析）

职责：
  1. LOINC/标题 → section_type（code 优先；42229-5 等通用 code 走 title；
     title 未命中继承父段；仍不中返回 None，由调用方落 other）；
  2. section 的直接 code/title 抽取；
  3. section 自身正文抽取（排除嵌套 section/title/code，保留段落边界）。

字段 owner：section_type/section_code/section_raw_title 属 corpus 结构标签，
不是语义理解；RAG 只继承，不重新分类。
"""
from __future__ import annotations

import re

from lxml import etree

from tools.corpus import config as _cfg

# 六安全段（字段契约 / 0002 §6.8）
SAFETY_TYPES = (
    "boxed_warning",
    "contraindications",
    "warnings_and_cautions",
    "adverse_reactions",
    "drug_interactions",
    "use_in_specific_populations",
)

LOINC_OID = "2.16.840.1.113883.6.1"
UNII_OID = "2.16.840.1.113883.4.9"

# 候选映射：仅用于内置兜底；最终以 corpus_config.l2_sections + 枚举报告为准
CODE_CANDIDATES = {
    "34066-1": "boxed_warning",
    "34067-9": "indications",
    "34068-7": "dosage_and_administration",
    "34069-5": "how_supplied",
    "34070-3": "contraindications",
    "34071-1": "warnings_and_cautions",
    "34073-7": "drug_interactions",
    "34076-0": "information_for_patients",
    "34084-4": "adverse_reactions",
    "34089-3": "description",
    "34090-1": "clinical_pharmacology",
    "43684-0": "use_in_specific_populations",
    "43685-7": "warnings_and_cautions",
}

# 标题兜底（归一化后匹配；顺序敏感：具体在前、宽泛在后）
TITLE_PATTERNS = (
    (re.compile(r"^boxed warning"), "boxed_warning"),
    (re.compile(r"^indications?( and usage)?$"), "indications"),
    (re.compile(r"^dosage and administration"), "dosage_and_administration"),
    (re.compile(r"^contraindications?$"), "contraindications"),
    (re.compile(r"^warnings and precautions$|^warnings and cautions$|^warnings$"),
     "warnings_and_cautions"),
    (re.compile(r"^adverse reactions?$"), "adverse_reactions"),
    (re.compile(r"^drug interactions?$"), "drug_interactions"),
    (re.compile(r"^use in specific populations$"), "use_in_specific_populations"),
    (re.compile(r"^description$"), "description"),
    (re.compile(r"^clinical pharmacology$"), "clinical_pharmacology"),
    (re.compile(r"^how supplied$"), "how_supplied"),
    (re.compile(r"^information for patients$|^patient counseling"), "information_for_patients"),
)

# 通用/未分类 code：不得按 code 直接定类型，必须走 title 或父段继承。
TITLE_FIRST_CODES = {"42229-5"}

_WS = re.compile(r"\s+")
_MAPPING_CACHE: tuple[dict[str, str], list[tuple[re.Pattern, str]], set[str]] | None = None

# 真实 DailyMed 标签存在 >256 层嵌套，必须 huge_tree；禁网络/实体解析
_XML_PARSER = etree.XMLParser(huge_tree=True, resolve_entities=False, no_network=True)


def parse_xml(xml_bytes: bytes):
    """SPL XML 统一入口；非法 XML 抛 lxml 异常，由调用方跳过。"""
    return etree.fromstring(xml_bytes, parser=_XML_PARSER)


def localname(el) -> str:
    """lxml 元素本地名（去命名空间）。"""
    return etree.QName(el).localname


def collapse_ws(text: str) -> str:
    """空白归一（不改变段落边界，边界由调用方决定）。"""
    return _WS.sub(" ", text or "").strip()


def normalize_title(title: str | None) -> str:
    """标题归一：小写、&→and、去标点、去前导节号、压缩空白、去尾部 section。"""
    if not title:
        return ""
    s = title.lower().replace("&", " and ")
    s = re.sub(r"[^a-z0-9 ]+", " ", s)
    s = _WS.sub(" ", s).strip()
    s = re.sub(r"^\d+(?:\s+\d+)*\s+", "", s)   # 8.4 / 8 4 / 13.1 → 去掉节号
    s = re.sub(r"\s+section$", "", s)
    return s


def _mapping() -> tuple[dict[str, str], list[tuple[re.Pattern, str]], set[str]]:
    """映射表：corpus_config.l2_sections 优先，内置候选兜底（进程内缓存）。"""
    global _MAPPING_CACHE
    if _MAPPING_CACHE is None:
        conf = (_cfg.load().get("l2_sections") or {})
        codes = dict(CODE_CANDIDATES)
        codes.update({str(k): str(v) for k, v in (conf.get("codes") or {}).items()})
        patterns = list(TITLE_PATTERNS)
        for item in conf.get("title_patterns") or []:
            patterns.append((re.compile(item["pattern"]), str(item["type"])))
        title_first = set(TITLE_FIRST_CODES) | {
            str(x) for x in (conf.get("title_first_codes") or [])
        }
        _MAPPING_CACHE = (codes, patterns, title_first)
    return _MAPPING_CACHE


def map_section(
    code: str | None, title: str | None, parent_type: str | None = None
) -> str | None:
    """映射优先级：code（通用 code 除外）→ title → 父段继承 → None。

    42229-5 是 SPL 的“未分类段”通用 code，大量复用（Pediatric Use、
    Nursing Mothers、不良反应子项）；必须按标题或父段语义归类。
    """
    codes, patterns, title_first = _mapping()
    if code and code in codes and code not in title_first:
        return codes[code]
    t = normalize_title(title)
    if t:
        for pattern, section_type in patterns:
            if pattern.search(t):
                return section_type
    if parent_type and parent_type != "container":
        return parent_type
    return None


def section_code(sec) -> str:
    """取 section 直接子级的 code：优先 LOINC，其次任意 code，最后兜底递归。"""
    for child in sec:
        if localname(child) == "code" and child.get("codeSystem") == LOINC_OID:
            return child.get("code") or ""
    for child in sec:
        if localname(child) == "code" and child.get("code"):
            return child.get("code") or ""
    el = sec.find(".//{*}code")
    return (el.get("code") or "") if el is not None else ""


def section_title(sec) -> str:
    """取 section 直接子级 title，空白归一。"""
    for child in sec:
        if localname(child) == "title":
            return collapse_ws(" ".join(child.itertext()))
    return ""


def _iter_own_text(el):
    """遍历元素自身文本，跳过嵌套 section；保留节点 tail（属于父级）。"""
    if el.text:
        yield el.text
    for child in el:
        if localname(child) == "section":
            if child.tail:
                yield child.tail
            continue
        yield from _iter_own_text(child)
        if child.tail:
            yield child.tail


def own_text(sec) -> str:
    """section 自身正文（排除嵌套 section/title/code），保留段落边界。

    规则：
      - 直接 <text> 子元素若含 <paragraph>/<item>，逐段归一后以空行连接；
      - 无段落结构时整体归一；
      - 其他非 section 子元素（表格/列表等）按块收集；
      - 嵌套 section 的正文永不并入父段。
    """
    blocks: list[str] = []
    for child in sec:
        name = localname(child)
        if name in ("section", "title", "code"):
            if child.tail:
                tail = collapse_ws(child.tail)
                if tail:
                    blocks.append(tail)
            continue
        if name == "text":
            paras = [p for p in child if localname(p) in ("paragraph", "item")]
            if paras:
                for p in paras:
                    text = collapse_ws(" ".join(_iter_own_text(p)))
                    if text:
                        blocks.append(text)
            else:
                text = collapse_ws(" ".join(_iter_own_text(child)))
                if text:
                    blocks.append(text)
        else:
            text = collapse_ws(" ".join(_iter_own_text(child)))
            if text:
                blocks.append(text)
        if child.tail:
            tail = collapse_ws(child.tail)
            if tail:
                blocks.append(tail)
    return "\n\n".join(blocks).strip()


def own_text_len(sec) -> int:
    """section 自身正文长度（与 own_text 同口径）。"""
    return len(own_text(sec))
