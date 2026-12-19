#!/usr/bin/env python3
"""audit_fields.py — corpus 制品字段审核（字段契约 字段契约的落地校验）

校验内容：
  ① 单制品字段：必填缺失 / 类型不符 / 枚举越界 / license 合法性 / year_status 一致；
  ② ID 规则：section_id 可复算（I-11）、corpus_id 前缀与 layer 匹配；
  ③ 跨制品不变量 I-1~I-12（见 字段契约）：主键唯一、覆盖率、摘要一致性、路径存在性。

特性：
  - `spl_sections`（246 万行 / 约 4 GB）流式读取，内存只保留必要摘要集合；
  - 报告双落盘：`docs/audit/FIELD_AUDIT.md`（人读）+ `field_audit_report.json`（机读）；
  - `--fix-safe` 只修无歧义项（缺 license 回填、lifecycle 冗余态），结构性问题只报不改；
  - 退出码：0 = 无阻断项，1 = 有阻断项（与 corpus_patrol.py 语义对齐）。

用法：
  python tools/corpus/qa/audit_fields.py                 # 全量审核
  python tools/corpus/qa/audit_fields.py --only spl_drugs,lifecycle
  python tools/corpus/qa/audit_fields.py --sample 5000   # 抽样（不变量按抽样结果标注）
  python tools/corpus/qa/audit_fields.py --fix-safe --dry-run
  python tools/corpus/qa/audit_fields.py --fix-safe --apply
"""
from __future__ import annotations

import argparse
import hashlib
import json
import re
import sys
from collections import defaultdict
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable, Iterator

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT))

from tools.corpus import config as _cfg  # noqa: E402
from tools.corpus import field_contract as fc  # noqa: E402
from tools.corpus.log import get_logger, setup_logging  # noqa: E402
from tools.corpus.qa.granularity import detect as granularity_detect  # noqa: E402
log = get_logger(__name__)


CORPUS = _cfg.corpus_root()
MANIFEST = _cfg.manifest_path()
OUT_DIR = ROOT / "docs" / "audit"
REPORT_MD = OUT_DIR / "FIELD_AUDIT.md"
REPORT_JSON = OUT_DIR / "field_audit_report.json"

# 已知偏差白名单：已立项跟踪、但尚不能修的结构性问题。
# 命中不算阻断，但必须在报告里显式列出（禁止悄悄放行）。
# 2026-10-22 G6 反向归并后冲突根因消失，白名单清零；新增条目必须同时登记 跟踪编号。
KNOWN_DEVIATIONS: dict[str, dict[str, str]] = {}


def _now() -> str:
    return datetime.now(timezone(timedelta(hours=8))).isoformat(timespec="seconds")


def _read_jsonl(path: Path) -> Iterator[dict]:
    if not path.exists():
        return
    with path.open(encoding="utf-8") as fh:
        for line in fh:
            line = line.strip()
            if line:
                yield json.loads(line)


def _manifest_entries() -> list[dict]:
    return json.loads(MANIFEST.read_text(encoding="utf-8"))["entries"]


# ---------------------------------------------------------------------------
# 制品 → (契约键, 行迭代器)
# ---------------------------------------------------------------------------

def _layer_manifests() -> Iterator[tuple[str, dict]]:
    for p in sorted((CORPUS / "ingest").glob("*/_manifest.jsonl")):
        group = p.parent.name
        for row in _read_jsonl(p):
            yield group, row


def _literature_rows() -> Iterator[tuple[str, dict]]:
    for layer, name in (("L5", "literature_manifest.jsonl"),
                        ("L6", "literature_l6_manifest.jsonl")):
        p = CORPUS / "ingest" / f"{layer.lower()}_literature" / name
        for row in _read_jsonl(p):
            yield layer, row


def _archive_rows() -> Iterator[tuple[str, dict]]:
    for layer in ("l5", "l6"):
        p = CORPUS / "archive" / f"{layer}_literature" / "archive_manifest.jsonl"
        for row in _read_jsonl(p):
            yield layer, row


ARTIFACT_LOADERS: dict[str, Callable[[], Iterator[dict]]] = {
    "manifest": lambda: iter(_manifest_entries()),
    "layer_manifest": lambda: (r for _, r in _layer_manifests()),
    "lifecycle": lambda: _read_jsonl(CORPUS / "lifecycle_index.jsonl"),
    "spl_drugs": lambda: _read_jsonl(CORPUS / "ingest" / "l2_spl" / "spl_drugs.jsonl"),
    "spl_sections": lambda: _read_jsonl(CORPUS / "ingest" / "l2_spl" / "spl_sections.jsonl"),
    "literature": lambda: (r for _, r in _literature_rows()),
    "archive": lambda: (r for _, r in _archive_rows()),
    "statpearls_index": lambda: _read_jsonl(
        CORPUS / "raw" / "l4_statpearls" / "statpearls_index.jsonl"),
}


def _contract_key_for_layer(group: str) -> str:
    return fc.LAYER_ARTIFACT.get(group, "layer_generic")


# ---------------------------------------------------------------------------
# 单制品校验
# ---------------------------------------------------------------------------

def audit_artifact(name: str, sample: int | None = None) -> dict:
    """校验单个制品，返回统计。"""
    stats = {"rows": 0, "issue_counts": defaultdict(int), "samples": [], "by_group": {}}

    def _tick(artifact_key: str, row: dict, group: str = "") -> None:
        stats["rows"] += 1
        g = stats["by_group"].setdefault(group or "-", {"rows": 0, "issues": 0})
        g["rows"] += 1
        issues = fc.validate_row(artifact_key, row) + fc.validate_common(row)
        if issues:
            g["issues"] += len(issues)
            for it in issues:
                stats["issue_counts"][it] += 1
                if len(stats["samples"]) < 40:
                    stats["samples"].append({
                        "corpus_id": row.get("corpus_id") or row.get("path") or row.get("bookid"),
                        "issue": it,
                    })
        return None

    if name == "manifest":
        for row in ARTIFACT_LOADERS[name]():
            _tick("manifest", row)
    elif name == "layer_manifest":
        for group, row in _layer_manifests():
            _tick(_contract_key_for_layer(group), row, group)
    elif name == "literature":
        for layer, row in _literature_rows():
            _tick("literature", row, layer)
    elif name == "archive":
        for layer, row in _archive_rows():
            _tick("archive", row, layer)
    else:
        for row in ARTIFACT_LOADERS[name]():
            _tick(name, row)
    return stats


# ---------------------------------------------------------------------------
# 不变量
# ---------------------------------------------------------------------------

def _digest(s: str) -> bytes:
    return hashlib.blake2b(s.encode("utf-8"), digest_size=8).digest()


SUBJECT_RE = re.compile(r"^[a-z][a-z0-9_]*$")
CJK_RE = re.compile(r"[\u4e00-\u9fff]")
RESIDUE_FIELDS = ("layer", "source_type", "reference_role", "year_status")


def subject_issues(rows: list[dict]) -> list[tuple[str, str]]:
    """subject 必须是英文 snake_case（原一次性迁移脚本的残留体检能力，已并入审核）。"""
    bad = []
    for r in rows:
        s = r.get("subject")
        if isinstance(s, str) and s and not SUBJECT_RE.match(s):
            bad.append((str(r.get("corpus_id") or r.get("path") or ""), s))
    return bad


def residual_issues(rows: list[dict]) -> list[tuple[str, str, str]]:
    """枚举字段不得残留中文（历史迁移的遗留体检）。"""
    bad = []
    for r in rows:
        for f in RESIDUE_FIELDS:
            v = r.get(f)
            if isinstance(v, str) and CJK_RE.search(v):
                bad.append((str(r.get("corpus_id") or r.get("path") or ""), f, v))
    return bad


def check_invariants() -> dict[str, dict]:
    """I-1~I-12 跨制品不变量。返回 {id: {ok, detail}}。"""
    out: dict[str, dict] = {}

    entries = _manifest_entries()
    a1_paths = {e["path"] for e in entries}

    # 层 manifest 索引
    lm_rows: list[dict] = []
    lm_ids: list[str] = []
    for group, row in _layer_manifests():
        row["_group"] = group
        lm_rows.append(row)
        lm_ids.append(row.get("corpus_id", ""))

    # lifecycle
    lc_rows = list(_read_jsonl(CORPUS / "lifecycle_index.jsonl"))
    lc_ids = {r.get("corpus_id") for r in lc_rows}
    lc_paths: set[str] = set()
    for r in lc_rows:
        for st in (r.get("states") or {}).values():
            if isinstance(st, dict) and st.get("path"):
                lc_paths.add(st["path"])

    # spl_drugs
    drugs = list(_read_jsonl(CORPUS / "ingest" / "l2_spl" / "spl_drugs.jsonl"))
    drug_ids = {r["corpus_id"] for r in drugs}
    drug_by_id = {r["corpus_id"]: r for r in drugs}

    # spl_sections（流式：唯一性 + 归属 + 计数 + section_id 复算）
    seen: set[bytes] = set()
    dup = 0
    orphan = 0
    bad_sid = 0
    per_corpus: dict[str, int] = defaultdict(int)
    sec_rows = 0
    for row in _read_jsonl(CORPUS / "ingest" / "l2_spl" / "spl_sections.jsonl"):
        sec_rows += 1
        sid = row.get("section_id", "")
        d = _digest(sid)
        if d in seen:
            dup += 1
        else:
            seen.add(d)
        cid = row.get("corpus_id", "")
        if cid not in drug_ids:
            orphan += 1
        else:
            per_corpus[cid] += 1
        if not fc.section_id_matches(sid, row.get("set_id", ""), row.get("section_path", "")):
            bad_sid += 1

    dup_ids = {cid for cid in lm_ids if lm_ids.count(cid) > 1} if len(lm_ids) != len(set(lm_ids)) else set()
    known_i1 = set(KNOWN_DEVIATIONS.get("I-1b", {}))
    out["I-1"] = {
        "ok": dup_ids <= known_i1,
        "detail": f"层 manifest corpus_id {len(lm_ids)} 行 / 唯一 {len(set(lm_ids))}"
                  + (f"；重复 {sorted(dup_ids)} 属已知偏差 {sorted(dup_ids & known_i1)}" if dup_ids else ""),
    }
    cross = defaultdict(set)
    for r in lm_rows:
        cross[r.get("corpus_id")].add(r["_group"])
    collide = {k: v for k, v in cross.items() if len(v) > 1}
    unknown_collide = {k: v for k, v in collide.items() if k not in known_i1}
    out["I-1b"] = {
        "ok": not unknown_collide,
        "detail": f"跨学科 corpus_id 冲突 {len(collide)} 个（已知 {len(collide) - len(unknown_collide)}，"
                  f"新增 {len(unknown_collide)}）: {list(collide)[:5]}",
    }

    # I-2 只校验「原始文件必须在 A1 有指纹」：
    #   - L2 的 path 全库指向同一 sidecar（spl_drugs.jsonl），StatPearls 的 txt 由
    #     statpearls_index.jsonl 溯源 —— 两者豁免；
    #   - parsed/cleaned/ingest 是派生产物，指纹在 lifecycle states，不要求在 A1。
    lm_paths: set[str] = set()
    for r in lm_rows:
        if r.get("_group") in ("l2_spl", "l4_statpearls"):
            continue
        if r.get("path"):
            lm_paths.add(r["path"])
        raw = (r.get("files") or {}).get("raw")
        if raw:
            lm_paths.add(raw)
    missing_in_a1 = sorted(p for p in lm_paths if p not in a1_paths)
    out["I-2"] = {
        "ok": not missing_in_a1,
        "detail": f"层 manifest（不含 L2/StatPearls）引用 {len(lm_paths)} 个路径，"
                  f"A1 未登记 {len(missing_in_a1)}: {missing_in_a1[:5]}",
    }

    sidecar_marks = ("_manifest.jsonl", "literature", "archive_manifest", "statpearls_index",
                     "_qa_report", "_patrol_report", "_report", "_index", "_cache",
                     "spl_drugs.jsonl", "spl_sections.jsonl",
                     "lifecycle_index", "_TEMPLATE", "_download.log", "metadata.jsonl")
    # G6：`files.raw_chapters` 是**目录级归属**（书的章节原件），目录下文件不各自成
    # 语料，故从「未覆盖」中排除；其余仍按文件级逐条核对。
    chapter_dirs = [v for r in lm_rows for k, v in (r.get("files") or {}).items()
                    if k == "raw_chapters" and v]
    uncovered = [p for p in sorted(a1_paths)
                 if p not in lm_paths and p not in lc_paths
                 and not any(m in p for m in sidecar_marks)
                 and not any(p.startswith(d.rstrip("/") + "/") for d in chapter_dirs)]
    out["I-3"] = {
        "ok": len(uncovered) <= 8,  # L2 zip 包级 raw 登记属已知粒度问题（D-7）
        "detail": f"A1 文件 {len(a1_paths)} 个，未被 A2/A3 覆盖 {len(uncovered)}"
                  f"（另有 {len(chapter_dirs)} 个目录级归属已豁免）: {uncovered[:6]}",
    }

    lit_ids = {r["corpus_id"] for _, r in _literature_rows() if r.get("corpus_id")}
    arc_ids = {r["corpus_id"] for _, r in _archive_rows() if r.get("corpus_id")}
    need = set(lm_ids) | drug_ids | lit_ids | arc_ids
    out["I-4"] = {
        "ok": need <= lc_ids,
        "detail": f"应覆盖 {len(need)} 个 corpus_id，lifecycle 缺 {len(need - lc_ids)}: {sorted(need - lc_ids)[:5]}",
    }

    out["I-5"] = {
        "ok": orphan == 0 and dup == 0,
        "detail": f"section {sec_rows} 行：重复 section_id {dup}，orphan corpus_id {orphan}",
    }

    # section_count 只存在于层 manifest（A2），spl_drugs（A4）不复制该字段
    lm_l2 = [r for r in lm_rows if r.get("_group") == "l2_spl"]
    lm_l2_count = {r["corpus_id"]: r.get("section_count") for r in lm_l2}
    count_mismatch = [cid for cid, n in per_corpus.items()
                      if lm_l2_count.get(cid) != n]
    absent = [cid for cid in lm_l2_count if cid not in per_corpus]
    out["I-6"] = {
        "ok": not count_mismatch and not absent,
        "detail": f"A2(L2).section_count 与 sidecar 实际行数不一致 {len(count_mismatch)}，"
                  f"无 section 的药品 {len(absent)}: {(count_mismatch + absent)[:5]}",
    }

    # A2(L2) 与 A4 的公共字段：set_id + 段类型摘要
    lm2_mismatch = [r["corpus_id"] for r in lm_l2
                    if (r.get("set_id") != drug_by_id.get(r["corpus_id"], {}).get("set_id")
                        or sorted(r.get("section_types") or [])
                        != sorted(drug_by_id.get(r["corpus_id"], {}).get("section_types") or []))]
    out["I-7"] = {
        "ok": not lm2_mismatch,
        "detail": f"Layer manifest(L2) {len(lm_l2)} 行，与 spl_drugs 的 set_id/section_types "
                  f"不一致 {len(lm2_mismatch)}: {lm2_mismatch[:5]}",
    }

    lic_bad = []
    for name in ("manifest", "layer_manifest", "lifecycle", "spl_drugs", "literature", "archive"):
        for row in ARTIFACT_LOADERS[name]():
            lic = row.get("license")
            if lic and lic not in fc.license_values(include_review=True):
                lic_bad.append((name, row.get("corpus_id") or row.get("path"), lic))
    out["I-8"] = {
        "ok": not lic_bad,
        "detail": f"非法 license {len(lic_bad)}: {lic_bad[:3]}",
    }

    enum_bad = 0
    for r in lm_rows:
        for key in ("source_type", "reference_role"):
            if r.get(key) and r[key] not in fc.enum_values(key):
                enum_bad += 1
    for r in lc_rows:
        for key in ("source_type", "reference_role", "year_status"):
            if r.get(key) and r[key] not in fc.enum_values(key):
                enum_bad += 1
    out["I-9"] = {"ok": enum_bad == 0, "detail": f"枚举越界 {enum_bad} 处"}

    year_bad = sum(1 for r in lc_rows if fc.validate_common({"year": r.get("year"),
                                                             "year_status": r.get("year_status")}))
    out["I-10"] = {"ok": year_bad == 0, "detail": f"year/year_status 不一致 {year_bad} 行"}

    out["I-11"] = {"ok": bad_sid == 0,
                   "detail": f"section_id 不可复算 {bad_sid} / {sec_rows}"}

    lit_bad = []
    for layer, r in _literature_rows():
        p = r.get("path", "")
        if p and not (CORPUS / p).exists():
            lit_bad.append((layer, r.get("corpus_id"), "path 不存在"))
        tier = r.get("hit_tier")
        if not (isinstance(tier, int) and 1 <= tier <= 6):
            lit_bad.append((layer, r.get("corpus_id"), f"hit_tier={tier}"))
        if r.get("primary_disease") and r.get("diseases") and r["primary_disease"] not in r["diseases"]:
            lit_bad.append((layer, r.get("corpus_id"), "primary_disease ∉ diseases"))
    out["I-12"] = {"ok": not lit_bad, "detail": f"文献 manifest 问题 {len(lit_bad)}: {lit_bad[:4]}"}

    # I-22 按层 reference_role（0002 v1.5）：锁定层必须等于层默认值；
    # L6 另需 updated_at（前沿时效，缺失即阻断——不得用 mtime 冒充）
    role_bad = []
    for layer, r in _literature_rows():
        row = {**r, "layer": r.get("layer") or layer}
        for msg in fc.reference_role_issues(row):
            role_bad.append((layer, r.get("corpus_id"), msg))
        if row["layer"] == "L6" and not str(r.get("updated_at") or "").strip():
            role_bad.append((layer, r.get("corpus_id"), "缺 updated_at（L6 必填）"))
    for r in lc_rows:
        for msg in fc.reference_role_issues(r):
            role_bad.append(("lifecycle", r.get("corpus_id"), msg))
    out["I-22"] = {"ok": not role_bad,
                   "detail": f"按层 reference_role/updated_at 问题 {len(role_bad)}: "
                             f"{role_bad[:4]}"}

    all_rows = lm_rows + lc_rows + entries + drugs
    subj_bad = subject_issues(all_rows)
    out["I-13"] = {"ok": not subj_bad,
                   "detail": f"subject 非英文 snake_case {len(subj_bad)}: {subj_bad[:5]}"}

    res_bad = residual_issues(all_rows)
    out["I-14"] = {"ok": not res_bad,
                   "detail": f"枚举字段中文残留 {len(res_bad)}: {res_bad[:5]}"}

    # I-18 粒度：书籍/指南必须作品级；同书名多文件或章节式文件名成批 → 阻断
    g_rows = [(Path("corpus/ingest") / row.get("_group", "") / "_manifest.jsonl", row)
              for row in lm_rows]
    g_bad = granularity_detect(g_rows)
    out["I-18"] = {"ok": not g_bad,
                   "detail": f"粒度违规 {len(g_bad)}: "
                             f"{[v.as_dict() for v in g_bad[:5]]}"}

    return out


# ---------------------------------------------------------------------------
# 安全项修复
# ---------------------------------------------------------------------------

def _year_status(year: Any) -> str:
    if isinstance(year, int) and not isinstance(year, bool):
        return "known"
    if isinstance(year, str) and year.isdigit() and len(year) == 4:
        return "known"
    return "unknown"


def collect_safe_fixes() -> dict[str, list]:
    """收集可无歧义修复项（只读，不写）。

    全部是「由已知事实直接补空」，不改变任何既有值：
      ① 文献 manifest 补 `license`（查 A1 同名 path；查不到填 unknown，
         对齐「year 不编造」纪律——license 是商用切分依据，绝不编造）/
         `license_status`（按最终 license 值派生：真实执照→known；
         unknown/All Rights Reserved→demo 事实特批，2026-10-23 双字段模型）/
         `source_type`（按层）/ `reference_role`（primary）/ `year_status`（由 year 派生）；
      ② 归档 manifest 补 `license`（查 A1 的 origin_path/archive_path）+
         `license_status`（同上派生）；
      ③ 无（主键与结构问题不在安全项范围）。
    """
    entries = _manifest_entries()
    lic_by_path = {e["path"]: e.get("license") for e in entries}

    lit_fix: list[dict] = []
    for layer, name in (("L5", "literature_manifest.jsonl"),
                        ("L6", "literature_l6_manifest.jsonl")):
        rel = f"ingest/{layer.lower()}_literature/{name}"
        for row in _read_jsonl(CORPUS / rel):
            patch: dict[str, Any] = {}
            if not row.get("license"):
                lic = lic_by_path.get(row.get("path", ""))
                patch["license"] = lic if lic else "unknown"
            # license_status 补齐（2026-10-23 双字段模型）：按最终 license 值派生
            final_lic = row.get("license") or patch.get("license", "unknown")
            if not row.get("license_status"):
                patch["license_status"] = fc.license_status_default(final_lic)
            if not row.get("source_type"):
                patch["source_type"] = "review" if layer == "L5" else "frontier"
            if not row.get("reference_role"):
                # 按层派生（L6 ⇒ supplementary）；不是无脑 primary
                patch["reference_role"] = fc.reference_role_for_layer(layer)
            if not row.get("year_status"):
                patch["year_status"] = _year_status(row.get("year"))
            if patch:
                lit_fix.append({"file": rel, "corpus_id": row["corpus_id"], "patch": patch})

    arc_fix: list[dict] = []
    for layer in ("l5", "l6"):
        rel = f"archive/{layer}_literature/archive_manifest.jsonl"
        for row in _read_jsonl(CORPUS / rel):
            patch: dict[str, Any] = {}
            if not row.get("license"):
                lic = (lic_by_path.get(row.get("origin_path", ""))
                       or lic_by_path.get(row.get("archive_path", "")))
                if lic:
                    patch["license"] = lic
            final_lic = row.get("license") or patch.get("license")
            if final_lic and not row.get("license_status"):
                patch["license_status"] = fc.license_status_default(final_lic)
            if patch:
                arc_fix.append({"file": rel, "corpus_id": row["corpus_id"], "patch": patch})

    return {"literature": lit_fix, "archive": arc_fix}


def apply_safe_fixes(fixes: dict[str, list]) -> dict[str, int]:
    """把安全项写回原文件（临时文件 + os.replace，原子替换）。"""
    applied: dict[str, int] = {}
    by_file: dict[str, dict[str, dict]] = defaultdict(dict)
    for kind, items in fixes.items():
        for item in items:
            by_file[item["file"]][item["corpus_id"]] = item["patch"]
            applied[kind] = applied.get(kind, 0) + 1

    for rel, patches in by_file.items():
        p = CORPUS / rel
        rows = list(_read_jsonl(p))
        for row in rows:
            patch = patches.get(row.get("corpus_id", ""))
            if not patch:
                continue
            for k, v in patch.items():
                if row.get(k) in (None, ""):  # 只补空值，绝不覆盖既有值
                    row[k] = v
        tmp = p.with_suffix(p.suffix + ".tmp")
        tmp.write_text("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows),
                       encoding="utf-8")
        tmp.replace(p)
    return applied


# ---------------------------------------------------------------------------
# 存量兜底值回滚（license 不编造纪律，2026-10-23）
# ---------------------------------------------------------------------------

FABRICATED_LICENSE = "CC BY (PMC OA)"  # 历史兜底值（2026-10-22 fix-safe 曾用）


def collect_license_rollbacks() -> dict[str, list]:
    """收集不可溯源的兜底 license 回滚候选（只读，不写）。

    判定：license == "CC BY (PMC OA)" 且 A1（MANIFEST 同 path）license ≠ 该值
    （含 A1 无此 path）→ 当初由兜底回填、无事实依据 → patch license=unknown。
    A1 同 path 同值 = 可溯源真值，保留；非兜底值不进候选。
    归档 manifest 按 origin_path / archive_path 双键回查。
    """
    entries = _manifest_entries()
    lic_by_path = {e["path"]: e.get("license") for e in entries}

    lit_rb: list[dict] = []
    for layer, name in (("L5", "literature_manifest.jsonl"),
                        ("L6", "literature_l6_manifest.jsonl")):
        rel = f"ingest/{layer.lower()}_literature/{name}"
        for row in _read_jsonl(CORPUS / rel):
            if row.get("license") != FABRICATED_LICENSE:
                continue
            if lic_by_path.get(row.get("path", "")) == FABRICATED_LICENSE:
                continue  # A1 可溯源 → 真值，保留
            lit_rb.append({"file": rel, "corpus_id": row["corpus_id"],
                           "patch": {"license": "unknown", "license_status": "demo"}})

    arc_rb: list[dict] = []
    for layer in ("l5", "l6"):
        rel = f"archive/{layer}_literature/archive_manifest.jsonl"
        for row in _read_jsonl(CORPUS / rel):
            if row.get("license") != FABRICATED_LICENSE:
                continue
            if any(lic_by_path.get(row.get(k, "")) == FABRICATED_LICENSE
                   for k in ("origin_path", "archive_path")):
                continue  # 任一键可溯源 → 真值，保留
            arc_rb.append({"file": rel, "corpus_id": row["corpus_id"],
                           "patch": {"license": "unknown", "license_status": "demo"}})

    return {"literature": lit_rb, "archive": arc_rb}


def rename_license_value(old: str, new: str) -> dict[str, int]:
    """license 值重命名迁移（一次性数据修正工具，非运行时映射层，2026-10-23）。

    对文献（L5/L6）与归档（l5/l6）manifest 逐行精确匹配 `license == old`
    替换为 new（不动其他字段、不改 license_status——值语义等价时 status 无需变）。
    备份沿用 `_migration_backup/` 惯例 + tmp 原子写；幂等（无匹配返回空 dict）。
    MANIFEST 由 registry_data 重建覆盖；层 manifest / lifecycle 全链重建跟随。
    """
    import shutil
    files = [
        "ingest/l5_literature/literature_manifest.jsonl",
        "ingest/l6_literature/literature_l6_manifest.jsonl",
        "archive/l5_literature/archive_manifest.jsonl",
        "archive/l6_literature/archive_manifest.jsonl",
    ]
    result: dict[str, int] = {}
    for rel in files:
        p = CORPUS / rel
        if not p.exists():
            continue
        rows = list(_read_jsonl(p))
        n = 0
        for row in rows:
            if row.get("license") == old:
                row["license"] = new
                n += 1
        if n:
            backup = CORPUS / "_migration_backup" / (rel + ".pre_rename")
            backup.parent.mkdir(parents=True, exist_ok=True)
            if not backup.exists():
                shutil.copy2(p, backup)
            tmp = p.with_suffix(p.suffix + ".tmp")
            tmp.write_text("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows),
                           encoding="utf-8")
            tmp.replace(p)
            result[rel] = n
    return result


def apply_license_rollbacks(rollbacks: dict[str, list]) -> dict[str, int]:
    """回滚兜底 license → unknown（覆盖该字段；写前备份 + 原子写）。

    与 apply_safe_fixes 的「只补空」不同：本类是**纠错回滚**——覆盖被判定
    为编造的既有值。备份落 `corpus/_migration_backup/{相对路径}.pre_rollback`。
    """
    import shutil
    applied: dict[str, int] = {}
    by_file: dict[str, dict[str, dict]] = defaultdict(dict)
    for kind, items in rollbacks.items():
        for item in items:
            by_file[item["file"]][item["corpus_id"]] = item["patch"]
            applied[kind] = applied.get(kind, 0) + 1

    for rel, patches in by_file.items():
        p = CORPUS / rel
        backup = CORPUS / "_migration_backup" / (rel + ".pre_rollback")
        backup.parent.mkdir(parents=True, exist_ok=True)
        if not backup.exists():
            shutil.copy2(p, backup)
        rows = list(_read_jsonl(p))
        for row in rows:
            patch = patches.get(row.get("corpus_id", ""))
            if patch:
                row.update(patch)  # 纠错回滚：覆盖兜底值
        tmp = p.with_suffix(p.suffix + ".tmp")
        tmp.write_text("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows),
                       encoding="utf-8")
        tmp.replace(p)
    return applied


# ---------------------------------------------------------------------------
# 报告
# ---------------------------------------------------------------------------

def _pass_rate(stats: dict) -> float:
    if not stats["rows"]:
        return 1.0
    bad = sum(stats["issue_counts"].values())
    return max(0.0, 1.0 - bad / stats["rows"])


def render_markdown(report: dict) -> str:
    lines = [
        "# 字段审核报告（FIELD_AUDIT）",
        "",
        f"> 生成：{report['generated_at']} ｜ 契约：`rag_config.yaml` ｜ 工具：`tools/corpus/qa/audit_fields.py`",
        f"> 结论：**{'有阻断项' if report['blocking'] else '通过'}** ｜ 阻断项 {len(report['blockers'])} 条",
        "",
        "## 一、制品通过率",
        "",
        "| 制品 | 行数 | 问题数 | 通过率 | 主要问题 |",
        "|---|---|---|---|---|",
    ]
    for name, st in report["artifacts"].items():
        top = sorted(st["issue_counts"].items(), key=lambda kv: -kv[1])[:2]
        top_s = "；".join(f"{k}×{v}" for k, v in top) or "—"
        lines.append(f"| {name} | {st['rows']:,} | {sum(st['issue_counts'].values()):,} "
                     f"| {_pass_rate(st):.2%} | {top_s} |")

    lines += ["", "## 二、跨制品不变量", "", "| # | 结果 | 说明 |", "|---|---|---|"]
    for iid, info in report["invariants"].items():
        lines.append(f"| {iid} | {'✅' if info['ok'] else '❌'} | {info['detail']} |")

    lines += ["", "## 三、问题明细（按制品，各取前 8 条）", ""]
    for name, st in report["artifacts"].items():
        if not st["samples"]:
            continue
        lines.append(f"### {name}")
        lines.append("")
        lines.append("| corpus_id / path | 问题 |")
        lines.append("|---|---|")
        for s in st["samples"][:8]:
            lines.append(f"| `{s['corpus_id']}` | {s['issue']} |")
        lines.append("")

    lines += ["## 四、阻断项", ""]
    if report["blockers"]:
        for b in report["blockers"]:
            lines.append(f"- {b}")
    else:
        lines.append("- 无")

    lines += ["", "## 五、安全项修复", ""]
    lines.append(f"- 候选：literature 补字段 {report['fixes_candidate'].get('literature', 0)} 条 / "
                 f"archive 补 license {report['fixes_candidate'].get('archive', 0)} 条")
    lines.append(f"- 实际写入：{report.get('fixes_applied') or '未执行'}")
    lines.append("")
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="corpus 制品字段审核（字段契约 契约）")
    ap.add_argument("--only", default="", help="逗号分隔的制品名（默认全部）")
    ap.add_argument("--sample", type=int, default=None, help="每制品最多读取行数（调试用）")
    ap.add_argument("--fix-safe", action="store_true", help="收集并执行安全项修复")
    ap.add_argument("--dry-run", action="store_true", help="只报告，不写文件")
    ap.add_argument("--apply", action="store_true", help="配合 --fix-safe 实际写入")
    ap.add_argument("--skip-sections", action="store_true", help="跳过 246 万行 section 全量校验")
    ap.add_argument("--rollback-license", action="store_true",
                    help="存量兜底 license 回滚审计（不可溯源的 CC BY（PMC OA）→ unknown；"
                         "默认 dry-run 展示候选，配合 --apply 执行）")
    ap.add_argument("--rename-license", action="append", metavar="OLD=NEW",
                    help="license 值重命名迁移（一次性数据修正，可重复；格式 OLD=NEW；"
                         "备份+原子写+幂等；非运行时映射层）")
    a = ap.parse_args(argv)

    only = [s.strip() for s in a.only.split(",") if s.strip()] or [
        "manifest", "layer_manifest", "lifecycle", "spl_drugs",
        "spl_sections", "literature", "archive", "statpearls_index",
    ]
    if a.skip_sections and "spl_sections" in only:
        only.remove("spl_sections")

    artifacts: dict[str, dict] = {}
    for name in only:
        st = audit_artifact(name, a.sample)
        st["issue_counts"] = dict(st["issue_counts"])
        artifacts[name] = st
        log.info(f"[{name}] {st['rows']:,} 行，问题 {sum(st['issue_counts'].values()):,}"
              f"（{_pass_rate(st):.2%} 通过）")

    invariants = check_invariants() if "spl_sections" in only or not a.only else {}
    if invariants:
        bad = [k for k, v in invariants.items() if not v["ok"]]
        log.info(f"[invariants] {len(invariants)} 项，未通过 {len(bad)}: {bad}")

    fixes = collect_safe_fixes()
    log.info(f"[fix-safe] 候选：literature 补字段 {len(fixes['literature'])} 行 / "
          f"archive 补 license {len(fixes['archive'])} 行")
    applied = None
    if a.fix_safe and a.apply and not a.dry_run:
        applied = apply_safe_fixes(fixes)
        log.info(f"[fix-safe] 已写入：{applied}")

    if a.rollback_license:
        rbs = collect_license_rollbacks()
        log.info(f"[rollback] 不可溯源兜底 license 候选：literature {len(rbs['literature'])} 行 / "
              f"archive {len(rbs['archive'])} 行（A1 可溯源者已保留）")
        if a.apply and not a.dry_run:
            applied_rb = apply_license_rollbacks(rbs)
            log.info(f"[rollback] 已回滚（备份 _migration_backup/）：{applied_rb}")

    for spec in (a.rename_license or []):
        old, sep, new = spec.partition("=")
        if not sep or not old or not new:
            log.error(f"[rename] 参数格式错误（需 OLD=NEW）: {spec!r}")
            continue
        counts = rename_license_value(old, new)
        log.info(f"[rename] {old!r} → {new!r}：{counts if counts else '无匹配'}")

    blockers = []
    for iid, info in invariants.items():
        if not info["ok"]:
            blockers.append(f"{iid} 未通过：{info['detail']}")
    # 放行线消费 corpus_config qa.pass_threshold（原硬编码 0.995，与 qa_corpus 同源）
    threshold = float(_cfg.load().get("qa", {}).get("pass_threshold", 0.995))
    for name, st in artifacts.items():
        rate = _pass_rate(st)
        if st["rows"] >= 100 and rate < threshold:
            blockers.append(f"{name} 通过率 {rate:.2%} < {threshold:.1%}")

    report = {
        "generated_at": _now(),
        "artifacts": artifacts,
        "invariants": invariants,
        "blocking": bool(blockers),
        "blockers": blockers,
        "fixes_candidate": {k: len(v) for k, v in fixes.items()},
        "fixes_applied": applied,
    }
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    REPORT_JSON.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    REPORT_MD.write_text(render_markdown(report), encoding="utf-8")
    log.info(f"[audit] 报告 → {REPORT_MD.relative_to(ROOT)} / {REPORT_JSON.relative_to(ROOT)}")
    log.info(f"[audit] 结论：{'阻断' if blockers else '通过'}（{len(blockers)} 项）")
    return 1 if blockers else 0


if __name__ == "__main__":
    setup_logging()
    sys.exit(main())
