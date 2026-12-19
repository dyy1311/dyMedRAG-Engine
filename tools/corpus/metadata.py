#!/usr/bin/env python3
"""metadata.py — layer / subject 受控值英文化（唯一归一规则）。

约定（2026-10-22 起为**输入契约**，不再是历史兼容层）：
  - layer：只接受 `L1`–`L6`（与 rag_config.enums.layer 一致），中文旧值不再转换，
    出现即由 `audit_fields` 的不变量 I-14 报出；
  - subject：英文 snake_case 键，L1 用学科组键（l1_*），L2=drug_label，
    L3=terminology，L4 按组（clinical_guideline/clinical_textbook/clinical_reference），
    L5/L6 用疾病 key（diabetes/stroke/...）；
  - title/license/note 是原文事实，不翻译、不改写。

归一的目的从「翻译旧值」改为「按来源事实推导规范键」（如 subject 由 group/layer 决定）。
"""
from __future__ import annotations

import re

from tools.corpus.field_contract import norm_id
from tools.corpus.source_types import normalize_source_type

VALID_LAYERS: tuple[str, ...] = ("L1", "L2", "L3", "L4", "L5", "L6")

# L4 组名 → subject 键
_L4_GROUP_SUBJECT = {
    "l4_guidelines": "clinical_guideline",
    "l4_clinical_textbook": "clinical_textbook",
    "l4_statpearls": "clinical_reference",
}

# 兜底 subject（按层）
_LAYER_FALLBACK = {
    "L1": "l1_general",
    "L2": "drug_label",
    "L3": "terminology",
    "L4": "clinical_knowledge",
    "L5": "literature_unclassified",
    "L6": "frontier_unclassified",
}

_KEY_RE = re.compile(r"^[a-z0-9_]+$")
_DISEASE_IN_PAREN = re.compile(r"（([a-z0-9_]+)")


def normalize_layer(value: object) -> str:
    """layer 归一：只做去空白/大写化，不做旧值翻译（合法性由 is_valid_layer 判定）。"""
    return str(value or "").strip().upper()


def group_from_path(path: object) -> str:
    """从 corpus 相对路径提取组名（如 raw/l1_cell_biology/x → l1_cell_biology）。"""
    parts = str(path or "").split("/")
    return parts[1] if len(parts) > 2 else ""


def layer_from_path(path: object) -> str:
    """从语料组名推层（`l6_literature/x.txt` → `L6`）；推不出返回空串。

    组名约定 `l{1..6}_*`（见 corpus_config.structure.paths），此处只做机械映射，
    不维护第二套组名清单；层合法性由 `is_valid_layer` 判定。
    """
    group = group_from_path(path)
    head = group[:2]
    if len(head) == 2 and head[0] == "l" and head[1] in "123456":
        return f"L{head[1]}"
    return ""


def normalize_subject(value: object, layer: object = "", group: object = "",
                      source_type: object = "") -> str:
    """把 subject 归一为英文键；title/license/note 不在此处理。

    L4 混合组（如 l4_guidelines 同时含指南与教科书）按 source_type 细分：
    guideline→clinical_guideline；textbook→clinical_textbook；
    clinical_reference→clinical_reference；其余按组兜底。
    """
    layer_key = normalize_layer(layer)
    group_key = str(group or "").strip()
    text = str(value or "").strip()

    if layer_key == "L1":
        if _KEY_RE.match(text) and text.startswith("l1_"):
            return text                 # 已是学科组键（lifecycle 旧行常见）
        if group_key.startswith("l1_"):
            return group_key
        return _LAYER_FALLBACK["L1"]
    if layer_key == "L2":
        return "drug_label"
    if layer_key == "L3":
        return "terminology"
    if layer_key == "L4":
        st = normalize_source_type(source_type)
        if st == "guideline":
            return "clinical_guideline"
        if st == "textbook":
            return "clinical_textbook"
        if st == "clinical_reference":
            return "clinical_reference"
        return _L4_GROUP_SUBJECT.get(group_key, "clinical_knowledge")

    if layer_key in ("L5", "L6"):
        if _KEY_RE.match(text):
            return text
        m = _DISEASE_IN_PAREN.search(text)
        if m:
            return m.group(1)
        return _LAYER_FALLBACK[layer_key]

    # 未知层：能保持英文键就保留，否则小写折叠（norm_id 唯一实现见 field_contract）
    if _KEY_RE.match(text):
        return text
    return norm_id(text)


def is_valid_layer(value: object) -> bool:
    return normalize_layer(value) in VALID_LAYERS


def is_valid_subject(value: object) -> bool:
    return bool(_KEY_RE.match(str(value or "").strip()))
