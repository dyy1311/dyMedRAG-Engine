#!/usr/bin/env python3
"""source_types.py — source_type 唯一枚举与合法性判定。

契约（2026-10-22 起）：
  - `source_type` 全链路英文枚举，避免中文值与 RAG/检索配置混用；
  - **不再接受中文输入**：`_inbox` 的 meta.json 若写中文，`ingest_inbox` 直接拒收；
  - 历史账本里的中文残留由 `audit_fields` 的不变量 I-14 检出，不做静默翻译。

字段语义：
  - textbook           教材（大学/专业教材；护理向仍由 reference_role=supplementary 区分）
  - clinical_reference 临床参考（如 StatPearls）
  - guideline          指南/共识（专业版建议边界的首选证据）
  - review             综述（L5 文献）
  - frontier           前沿文献（L6，仅作延伸视角）
  - terminology        术语（L3，只做实体对齐，不进入回答）
  - drug_label         药品说明书（L2 SPL，法定事实源）
"""
from __future__ import annotations

# 合法英文枚举（顺序与 rag_config.enums.source_type 一致）
VALID_SOURCE_TYPES: tuple[str, ...] = (
    "textbook",
    "clinical_reference",
    "guideline",
    "review",
    "frontier",
    "terminology",
    "drug_label",
)


def normalize_source_type(value: object) -> str:
    """source_type 归一：只做去空白/小写，不翻译旧中文值（未知值由调用方拒收）。"""
    return str(value or "").strip().lower()


def is_valid_source_type(value: object) -> bool:
    """判断值是否属于英文枚举（严格，不接受中文）。"""
    return normalize_source_type(value) in VALID_SOURCE_TYPES
