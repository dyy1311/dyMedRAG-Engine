#!/usr/bin/env python3
"""field_contract.py — corpus 制品字段契约（`rag_config.yaml` 的机读形态）

职责：
  1. 声明每类制品（MANIFEST / 层 manifest / lifecycle / spl_drugs / spl_sections /
     文献 manifest / 归档 manifest / StatPearls 索引）的字段：名称、类型、必填、
     可空、枚举引用、owner、说明；
  2. 提供 ID 构成规则与复算函数（norm_id / corpus_id / section_id）；
  3. 提供 validate_row()：单行字段校验，供 audit_fields.py 与入库写入器共用。

单一事实源：
  - 枚举一律运行时读 `rag_config.yaml`（enums / license_policy），本模块**不复制**
    枚举值；配置改了校验立即跟随；
  - `content_type` 已于 2026-10-23 并入 rag_config（现 22 值：L2 四值 + 0008 区块 16 值
    + blank + off_topic + table，body 共有；字段契约），原 LEGACY 内置声明删除。

用法：
  from tools.corpus.field_contract import validate_row, ARTIFACTS
  issues = validate_row("spl_sections", row)
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Iterable

import yaml

ROOT = Path(__file__).resolve().parents[2]
RAG_CFG_PATH = ROOT / "rag_config.yaml"

STATUS_VALUES = ("active", "archived", "deleted", "qa_failed")

_RAG: dict[str, Any] | None = None


def rag_cfg() -> dict[str, Any]:
    """加载 rag_config.yaml（进程内缓存）。"""
    global _RAG
    if _RAG is None:
        if not RAG_CFG_PATH.exists():
            raise FileNotFoundError(f"缺少配置文件: {RAG_CFG_PATH}")
        _RAG = yaml.safe_load(RAG_CFG_PATH.read_text(encoding="utf-8"))
    return _RAG


def enum_values(key: str) -> tuple[str, ...]:
    """按枚举名取合法值（含内置枚举；content_type 已于 2026-10-23 入配置）。"""
    if key == "status":
        return STATUS_VALUES
    return tuple(rag_cfg()["enums"][key])


def license_values(include_review: bool = True) -> tuple[str, ...]:
    """license 合法值：valid_values ∪ review_required（后者合法但需复核）。"""
    pol = rag_cfg()["license_policy"]
    vals = list(pol["valid_values"])
    if include_review:
        vals += list(pol.get("review_required") or [])
    return tuple(vals)


# 受限执照事实（2026-10-23 双字段模型）：必须特批（license_status=demo）。
#   "unknown"  = 无证书信息/无法获取（A-6/A-7 兜底产物，真的一无所知）
#   "All Rights Reserved" = 确知版权保留、无开放许可（明确的负面事实，如实记录）
RESTRICTED_LICENSE_VALUES = ("unknown", "All Rights Reserved")


def license_status_default(license: str) -> str:
    """license 值 → 默认 license_status（写入器默认值，与 year_status 派生同构）。

    真实执照（valid ∪ review，执照事实明确且支持当前用途）→ "known"；
    受限事实值（unknown / All Rights Reserved）→ "demo"（事实特批）。
    人为可显式覆盖（模板/registry_data）；物理值与派生值不一致由
    validate_common 的不变量 I-b 报出。
    """
    return "demo" if license in RESTRICTED_LICENSE_VALUES else "known"


# ---------------------------------------------------------------------------
# 按层 reference_role（0002 v1.5：L6 只作前沿视角 → supplementary）
# ---------------------------------------------------------------------------
# 策略唯一事实源 = rag_config.payload.reference_role_by_layer / reference_role_locked_layers；
# 本模块只做派生与校验，不复制第二套层→角色映射。

def reference_role_by_layer() -> dict[str, str]:
    """层 → 默认 reference_role（读配置，改配置即生效）。"""
    return dict(rag_cfg()["payload"]["reference_role_by_layer"])


def reference_role_locked_layers() -> tuple[str, ...]:
    """role 被锁定的层（必须等于层默认值，不允许逐条覆盖）。"""
    return tuple(rag_cfg()["payload"]["reference_role_locked_layers"])


def reference_role_for_layer(layer: str) -> str:
    """按层派生默认 reference_role；未注册的层抛 KeyError（不静默回落）。"""
    mapping = reference_role_by_layer()
    key = str(layer or "")
    if key not in mapping:
        raise KeyError(
            f"未注册的层: {layer!r}（rag_config.payload.reference_role_by_layer）")
    return mapping[key]


def reference_role_issues(row: dict) -> list[str]:
    """锁定层的 role 必须等于层默认值（L6⇒supplementary、L3⇒not_applicable）。

    非锁定层（L1/L2/L4/L5）不校验等值——L1 护理/职业向的 `supplementary`
    逐书覆盖是合法事实，不能按层一刀切。
    """
    layer = str(row.get("layer") or "")
    if layer not in reference_role_locked_layers():
        return []
    want = reference_role_for_layer(layer)
    role = row.get("reference_role")
    if role in (None, ""):
        return [f"{layer} 缺 reference_role（应为 {want}）"]
    if role != want:
        return [f"{layer} 的 reference_role 必须为 {want}，实际 {role!r}"]
    return []


# ---------------------------------------------------------------------------
# 字段声明
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class FieldSpec:
    """一个字段的契约声明。"""

    name: str
    type: str = "str"            # str|int|float|bool|list|dict|year|any
    required: bool = False
    nullable: bool = True
    enum: str | None = None      # 枚举键（见 enum_values）
    owner: str = "corpus"        # corpus|rag|derived
    note: str = ""
    min_value: float | None = None   # 数值字段下界（float/int 类型时校验）
    max_value: float | None = None   # 数值字段上界


@dataclass
class ArtifactSpec:
    """一类制品的字段契约。

    `required_any` 用于「至少其一必填」的字段组（如 path 与 files 二选一）。
    """

    key: str
    title: str
    fields: list[FieldSpec] = field(default_factory=list)
    required_any: list[tuple[str, ...]] = field(default_factory=list)

    def field_map(self) -> dict[str, FieldSpec]:
        return {f.name: f for f in self.fields}

    def names(self) -> set[str]:
        return {f.name for f in self.fields}


def _f(name: str, type_: str = "str", required: bool = False,
       enum: str | None = None, owner: str = "corpus", note: str = "",
       min_value: float | None = None, max_value: float | None = None) -> FieldSpec:
    return FieldSpec(name=name, type=type_, required=required, nullable=not required,
                     enum=enum, owner=owner, note=note,
                     min_value=min_value, max_value=max_value)


# 基础字段（多制品共用）
_BASE = [
    _f("corpus_id", required=True, note="自然键主键，见 §2.1"),
    _f("layer", required=True, enum="layer"),
    _f("source_type", required=True, enum="source_type"),
    _f("title", required=True, note="作品/药品/论文名，保留原文语言"),
    _f("license", required=True, note="许可证原文，缺失不得入库"),
    _f("license_status", required=True, enum="license_status",
       note="治理决策（known/demo）；派生见 license_status_default"),
    _f("subject", required=True, note="英文 snake_case 学科/疾病/药品键"),
    _f("reference_role", required=True, enum="reference_role"),
]

ARTIFACTS: dict[str, ArtifactSpec] = {
    # A1 总 MANIFEST（文件级）
    "manifest": ArtifactSpec("manifest", "docs/MANIFEST.json entries", [
        _f("path", required=True, note="主键，相对 corpus/ 的 POSIX 路径"),
        _f("size_bytes", "int", required=True),
        _f("size_human", note="展示用", owner="derived"),
        _f("sha256", required=True, note="64 hex"),
        _f("layer", required=True, enum="layer"),
        _f("source_type", required=True, enum="source_type"),
        _f("subject", required=True),
        _f("title", required=True),
        _f("license", required=True),
        _f("license_status", required=True, enum="license_status"),
        _f("license_type"),
        _f("note"),
        _f("year", "year", note="4 位年份或 unknown，禁止编造"),
        _f("reference_role", required=True, enum="reference_role"),
        _f("last_maintained_at", required=True, note="ISO8601"),
    ]),
    # A2 层 manifest：L1 书级
    "layer_l1_book": ArtifactSpec("layer_l1_book", "层 manifest（L1 书级）", [
        *_BASE,
        _f("files", "dict", required=True, note="{raw,parsed,cleaned,ingest} 四态路径"),
    ]),
    # A2 层 manifest：L1 章节级（biochemistry / cell_biology）
    "layer_l1_chapter": ArtifactSpec("layer_l1_chapter", "层 manifest（L1 章节级）", [
        *_BASE,
        _f("path", required=True),
    ]),
    # A2 层 manifest：L2 药品
    "layer_l2": ArtifactSpec("layer_l2", "层 manifest（L2 药品）", [
        *_BASE,
        _f("year", "year"),
        _f("year_status", required=True, enum="year_status"),
        _f("path", required=True),
        _f("sections_path", required=True),
        _f("section_count", "int", required=True),
        _f("section_types", "list", required=True),
        _f("safety_section_types", "list", required=True),
        _f("version_date"),
        _f("source_zip"),
        _f("set_id", required=True),
    ]),
    # A2 层 manifest：L3 / L4 指南 / L4 临床教材（path 与 files 二选一）
    "layer_generic": ArtifactSpec("layer_generic", "层 manifest（L3 / L4 指南 / 临床教材）", [
        *_BASE,
        _f("path"),
        _f("files", "dict"),
    ], required_any=[("path", "files")]),
    # A2 层 manifest：L4 StatPearls
    "layer_statpearls": ArtifactSpec("layer_statpearls", "层 manifest（L4 StatPearls）", [
        _f("corpus_id", required=True),
        _f("layer", required=True, enum="layer"),
        _f("source_type", required=True, enum="source_type"),
        _f("title", required=True),
        _f("license", required=True),
        _f("license_status", required=True, enum="license_status"),
        _f("year", "year"),
        _f("year_status", required=True, enum="year_status"),
        _f("reference_role", required=True, enum="reference_role"),
        _f("status"),
        _f("audience"),
        _f("subject", required=True),
        _f("path", required=True),
    ]),
    # A3 lifecycle
    "lifecycle": ArtifactSpec("lifecycle", "lifecycle_index.jsonl", [
        *_BASE,
        _f("year", "year"),
        _f("year_status", required=True, enum="year_status"),
        _f("status", required=True, enum="status"),
        _f("states", "dict", required=True, note="七态 {path,sha256,tool,ts}，同哈希文本直传为 text_copy"),
        _f("manifest_pointers", "dict", required=True),
        _f("set_id"),
    ]),
    # A4 spl_drugs
    "spl_drugs": ArtifactSpec("spl_drugs", "spl_drugs.jsonl（L2 药品级）", [
        _f("corpus_id", required=True),
        _f("set_id", required=True),
        _f("drug_name", required=True, note="对应层 manifest 的 title（D-5）"),
        _f("entity_ids", "dict", required=True),
        _f("entity_keys", "list", required=True),
        _f("active_ingredients", "list", required=True),
        _f("brand_names", "list", required=True),
        _f("section_types", "list", required=True),
        _f("safety_section_types", "list", required=True),
        _f("version_date", required=True),
        _f("year", "year", required=True),
        _f("year_status", required=True, enum="year_status"),
        _f("source_zip", required=True),
        _f("schema_version", "int", required=True),
    ]),
    # A5 spl_sections
    "spl_sections": ArtifactSpec("spl_sections", "spl_sections.jsonl（L2 section 级）", [
        _f("section_id", required=True, note="L2-SPL-{set_id}:{section_path}"),
        _f("section_path", required=True),
        _f("corpus_id", required=True),
        _f("set_id", required=True),
        _f("section_type", required=True, enum="section_type"),
        _f("section_raw_title", required=True),
        _f("section_code"),
        _f("parent_section_id", note="顶层为 null"),
        _f("ordinal", "int", required=True),
        _f("text", required=True),
        _f("text_hash", required=True, note="sha256(text)，64 hex"),
        _f("char_count", "int", required=True),
        _f("is_safety", "bool", required=True),
        _f("content_type", required=True, enum="content_type"),
        _f("is_content", "bool", required=True),
        _f("schema_version", "int", required=True),
    ]),
    # A6/A7 文献 manifest（license/source_type/reference_role/year_status 由 D-2 补齐）
    "literature": ArtifactSpec("literature", "文献 manifest（L5/L6）", [
        _f("corpus_id", required=True),
        _f("layer", required=True, enum="layer"),
        _f("source_type", required=True, enum="source_type"),
        _f("reference_role", required=True, enum="reference_role"),
        _f("license", required=True),
        _f("license_status", required=True, enum="license_status"),
        _f("year", "year"),
        _f("year_status", required=True, enum="year_status"),
        _f("pmcid", required=True),
        _f("pmid"),
        _f("title", required=True),
        _f("citations", "int"),
        _f("primary_disease", required=True),
        _f("diseases", "list", required=True),
        _f("hit_tier", "int", required=True),
        _f("path", required=True),
        # L6 必填、L5 不适用 → 制品级声明为可选，层内必填由 I-22 阻断
        _f("updated_at", note="L6 抓取/更新日（取 A1 last_maintained_at，禁 mtime）；L5 不用"),
    ]),
    # A8 归档 manifest
    "archive": ArtifactSpec("archive", "archive_manifest.jsonl", [
        _f("corpus_id", required=True),
        _f("pmcid", required=True),
        _f("spectrum", required=True),
        _f("tier", "int"),
        _f("title", required=True),
        _f("reason", required=True),
        _f("archived_at", required=True),
        _f("origin_path", required=True),
        _f("archive_path", required=True),
        _f("layer", required=True, enum="layer"),
        _f("reference_role", enum="reference_role",
           note="按层派生（L6 ⇒ supplementary），2026-10-28 起归档时写入"),
        _f("license"),
        _f("license_status", enum="license_status", note="与 license 同空同有（归档行回填）"),
    ]),
    # A9 StatPearls 索引
    "statpearls_index": ArtifactSpec("statpearls_index", "statpearls_index.jsonl", [
        _f("bookid", required=True),
        _f("title", required=True),
        _f("pmid"),
        _f("year", "year"),
        _f("status"),
        _f("audience"),
        _f("layer", required=True, enum="layer"),
        _f("source_type", required=True, enum="source_type"),
        _f("license", required=True),
        _f("license_status", required=True, enum="license_status"),
        _f("mesh", "list"),
        _f("categories", "list"),
        _f("versions", "dict"),
        _f("clean_flags", "dict"),
        _f("subject", required=True),
    ]),
    # A11 内容级区块 sidecar（0008/chunk 阶段；只标记不删除，ingest 字节不变）
    "blocks": ArtifactSpec("blocks", "内容级区块 sidecar（chunk/segment/<group>/{stem}.blocks.jsonl）", [
        _f("corpus_id", required=True),
        _f("content_type", required=True, enum="content_type"),
        _f("line_start", "int", required=True, note="1-based 闭区间，指向只读 corpus ingest 最终态"),
        _f("line_end", "int", required=True),
        _f("rule_id", required=True,
           note="R-0~R-29 / default / human_exclude / review_body / review_unknown / "
                "review_final / review_guard（R-14/R-18/R-26 已废弃；S-* 已废除）"),
        _f("decided_by", required=True, enum="decided_by"),
        _f("confidence", "float", required=True, min_value=0.0, max_value=1.0,
           note="0-1：规则命中=1.0；模型判定按台账 confidence_tier 落 1.0/0.8/0.5；降级=0.3"),
        _f("note"),
        _f("line_ranges", "list",
           note="blank 集合行专有：1-based 闭区间集合 [[s,e],...]，升序不重叠；仅 content_type=blank 允许携带"),
        _f("provenance", "dict",
           note="仅发生类型变更的行：{ledger, ledger_sha256, review_id, from_type, to_type}；"
                "终态 need_human 再加 need_human_reason；"
                "keep 与未变更行不写（用 note=body_review:keep:{review_id} 落痕）"),
    ]),
    # A13 chunk 账本（0008/chunk 阶段；一 corpus_id 一行，独立记账）
    "chunk_manifest": ArtifactSpec("chunk_manifest", "chunk 账本（chunk/manifest.jsonl）", [
        _f("corpus_id", required=True, note="主键；必须 ∈ corpus 层 manifest"),
        _f("layer", required=True, enum="layer"),
        _f("source_type", required=True, enum="source_type"),
        _f("input_path", required=True, note="corpus ingest 相对路径（.md/.txt/.html）"),
        _f("input_sha256", required=True, note="== MANIFEST sha256 == 实际文件 sha256（H-2）"),
        _f("line_count", "int", required=True, note="ingest 行数，必须等于 A11 无缝覆盖行数"),
        _f("content_types", "dict", required=True, note="content_type 区块聚合计数（A11 聚合，H-3）"),
        _f("blocks_path", required=True),
        _f("blocks_sha256", required=True, note="解析基准：放回前的 A11 文件字节"),
        _f("chunk_status", required=True, enum="chunk_status"),
        _f("updated_at", required=True, note="ISO8601"),
        _f("a11_sha256", note="封口后的 A11 文件字节（H-3 以本字段为准；QA 不改此字段）"),
        _f("ledgers", "list",
           note="四张台账引用 [{ledger_id, sha256, path}]，ledger_id={corpus_id}:{stage}，path 相对 chunk/"),
        _f("blocked_reason", enum="blocked_reason",
           note="单篇失败原因（FR-19）；ready 行为 null"),
    ]),
    # A14 图件事实表（0009/graph；契约层，未落地）
    "figure": ArtifactSpec("figure", "图件事实表（graph/manifests/figure_manifest.jsonl）", [
        _f("figure_id", required=True, note="FIG-{norm_id(corpus_id)}-{parsed_line}-{sha8}"),
        _f("corpus_id", required=True),
        _f("work_title", required=True),
        _f("chapter_ordinal", "int", required=True),
        _f("chapter_title", required=True),
        _f("section_ordinal", "int", note="可为 null（无节的作品）"),
        _f("section_title", note="可为 null"),
        _f("unit_path", required=True, note="{chapter_ordinal}/{section_ordinal}"),
        _f("parsed_line", "int", required=True),
        _f("ingest_line", "int", note="对齐失败为 null"),
        _f("map_confidence", "float", required=True, min_value=0.0, max_value=1.0),
        _f("image_path", required=True),
        _f("image_sha256", required=True),
        _f("caption"),
        _f("context_before"),
        _f("context_after"),
        _f("ref_status", required=True, note="referenced / caption_only"),
        _f("figure_type"),
        _f("summary"),
        _f("embedding_ref"),
        _f("license", required=True),
        _f("license_status", required=True, enum="license_status"),
        _f("schema_version", "int", required=True),
    ]),
}

# 层 manifest 组 → 制品键（audit 用）
LAYER_ARTIFACT = {
    "l1_anatomy": "layer_l1_book", "l1_biostatistics": "layer_l1_book",
    "l1_genetics": "layer_l1_book", "l1_histology": "layer_l1_book",
    "l1_immunology": "layer_l1_book", "l1_microbiology": "layer_l1_book",
    "l1_nutrition": "layer_l1_book", "l1_pathology": "layer_l1_book",
    "l1_pathophysiology": "layer_l1_book", "l1_pharmacology": "layer_l1_book",
    "l1_physiology": "layer_l1_book", "l1_neuroscience": "layer_l1_book",
    "l1_biochemistry": "layer_l1_chapter", "l1_cell_biology": "layer_l1_chapter",
    "l2_spl": "layer_l2",
    "l3_terminology": "layer_generic",
    "l4_guidelines": "layer_generic", "l4_clinical_textbook": "layer_generic",
    "l4_statpearls": "layer_statpearls",
}


# ---------------------------------------------------------------------------
# ID 规则
# ---------------------------------------------------------------------------

def norm_id(s: str) -> str:
    """corpus_id 片段规范化：小写、非字母数字折叠为下划线、折叠重复、去首尾。"""
    return re.sub(r"_+", "_", re.sub(r"[^a-z0-9]+", "_", s.lower())).strip("_")


CORPUS_ID_PREFIX = {
    "L1": "L1-TEX", "L2": "L2-SPL", "L3": "L3", "L4": "L4-GDL",
    "L5": "L5-LIT", "L6": "L6-LIT",
}

SECTION_ID_RE = re.compile(r"^L2-SPL-(?P<set_id>[0-9A-Fa-f-]{36}):(?P<path>\S+)$")


def section_id(set_id: str, section_path: str) -> str:
    """L2 section 主键（可复算）。"""
    return f"L2-SPL-{set_id}:{section_path}"


def section_id_matches(value: str, set_id: str, section_path: str) -> bool:
    """校验 section_id 是否可由 (set_id, section_path) 复算。"""
    return value == section_id(set_id, section_path)


# ---------------------------------------------------------------------------
# 校验
# ---------------------------------------------------------------------------

def _is_year(v: Any) -> bool:
    """year：int（1800-2200）/ 4 位数字字符串 / `unknown`。禁止编造。"""
    if isinstance(v, bool):
        return False
    if isinstance(v, int):
        return 1800 <= v <= 2200
    if isinstance(v, str):
        return v == "unknown" or (v.isdigit() and len(v) == 4)
    return False


_TYPE_CHECK = {
    "str": lambda v: isinstance(v, str),
    "int": lambda v: isinstance(v, int) and not isinstance(v, bool),
    "float": lambda v: isinstance(v, (int, float)) and not isinstance(v, bool),
    "bool": lambda v: isinstance(v, bool),
    "list": lambda v: isinstance(v, list),
    "dict": lambda v: isinstance(v, dict),
    "year": _is_year,
    "any": lambda v: True,
}


def validate_row(artifact: str, row: dict, *, strict_extra: bool = False) -> list[str]:
    """校验一行是否满足制品契约。

    返回问题描述列表（空 = 通过）。`strict_extra=True` 时，契约外字段也算问题。
    """
    spec = ARTIFACTS.get(artifact)
    if spec is None:
        return [f"未知制品: {artifact}"]

    issues: list[str] = []
    fm = spec.field_map()

    for name, fs in fm.items():
        if name not in row:
            if fs.required:
                issues.append(f"缺必填字段: {name}")
            continue
        value = row[name]
        if value is None:
            if fs.required:
                issues.append(f"必填字段为 null: {name}")
            continue
        if not _TYPE_CHECK.get(fs.type, _TYPE_CHECK["any"])(value):
            issues.append(f"类型不符: {name} 期望 {fs.type}，实际 {type(value).__name__}")
            continue
        if fs.enum:
            allowed = enum_values(fs.enum)
            if value not in allowed:
                issues.append(f"枚举越界: {name}={value!r} 不在 {fs.enum}")
        if fs.min_value is not None and value < fs.min_value:
            issues.append(f"数值越界: {name}={value} < {fs.min_value}")
        if fs.max_value is not None and value > fs.max_value:
            issues.append(f"数值越界: {name}={value} > {fs.max_value}")

    for group in spec.required_any:
        if not any(row.get(k) not in (None, "", {}, []) for k in group):
            issues.append(f"必填其一缺失: {' / '.join(group)}")

    # 层相关规则只挂 literature 制品（影响面收窄：A1/A2/A3 走 audit 不变量 I-22）
    if artifact == "literature":
        issues += reference_role_issues(row)

    if strict_extra:
        for name in row:
            if name not in fm:
                issues.append(f"契约外字段: {name}")

    return issues


def validate_common(row: dict) -> list[str]:
    """跨制品通用规则：license 合法、year/year_status 一致、license_status 不变量 I-b。

    I-b（条件式，行含 license_status 才校验——迁移过渡态对齐 year_status 先例）：
      license ∈ RESTRICTED ⟺ license_status="demo"（受限执照必须特批；
      特批必须配受限值）。任一方向违反 = 非法组合。
    """
    issues: list[str] = []
    lic = row.get("license")
    if lic not in (None, ""):
        if lic not in license_values(include_review=True):
            issues.append(f"license 非合法值: {lic!r}")
    if "license_status" in row:
        st = row.get("license_status")
        if lic in RESTRICTED_LICENSE_VALUES and st == "known":
            issues.append(f"非法组合：license={lic!r} 受限但未特批（license_status 应为 demo）")
        if st == "demo" and lic not in RESTRICTED_LICENSE_VALUES:
            issues.append(f"非法组合：license_status=demo 但 license={lic!r} 非受限值")
    if "year_status" in row:
        ys = row.get("year_status")
        year = row.get("year")
        if ys == "known" and not (isinstance(year, int) or (isinstance(year, str) and year.isdigit())):
            issues.append(f"year_status=known 但 year={year!r}")
        if ys == "unknown" and isinstance(year, int):
            issues.append(f"year_status=unknown 但 year={year}")
    return issues


def validate_many(artifact: str, rows: Iterable[dict],
                  *, limit: int | None = None) -> dict[str, int]:
    """批量校验，返回「问题 → 次数」计数（limit 为最大报错种类截断）。"""
    counts: dict[str, int] = {}
    for row in rows:
        for issue in validate_row(artifact, row) + validate_common(row):
            key = issue.split(":", 1)[0] + (":" + issue.split(":", 1)[1].split("=")[0] if ":" in issue else "")
            counts[key] = counts.get(key, 0) + 1
            if limit and len(counts) >= limit:
                return counts
    return counts
