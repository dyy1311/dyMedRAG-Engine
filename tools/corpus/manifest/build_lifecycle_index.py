#!/usr/bin/env python3
"""build_lifecycle_index.py — F6 溯源总线（附录 B.7 契约的实现）

生成 corpus/lifecycle_index.jsonl：每条语料一行，corpus_id 主键，
七态 states{path, sha256, tool, ts}、manifest_pointers、status。

派生源（不重算文件 hash，复用已存指纹，O(条目数)）：
  ① docs/MANIFEST.json（path → sha256/license/layer 索引）
  ② ingest/{组}/_manifest.jsonl（L1 教材 files 三态；其余组单态）
  ③ ingest/l5|6_literature/literature_manifest.jsonl（文献单态合并）
  ④ archive/l5|6_literature/archive_manifest.jsonl（归档行挂双 sha256）
  ⑤ raw/l4_statpearls/statpearls_index.jsonl（StatPearls 三版）
  ⑥ MANIFEST 兜底：未被上述覆盖的非 sidecar 条目（如 SPL zip、指南 pdf）

语义：
  - append-only：重跑时按 corpus_id 合并，旧行独有态保留（时间线不丢）；
  - 物理丢失：主路径不存在 → status="deleted"（保留行并标记）；
  - register_raw()：公共接口，F1 inbox 管线消费（首记 raw，幂等）。

用法：python tools/corpus/manifest/build_lifecycle_index.py [--merge-only]
"""
from __future__ import annotations

import argparse
import hashlib
import json
import re
import sys
import tempfile
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT))

from tools.corpus import config as _cfg  # noqa: E402
from tools.corpus.field_contract import (  # noqa: E402
    license_status_default,
    reference_role_for_layer,
    reference_role_locked_layers,
)
from tools.corpus.metadata import (  # noqa: E402
    group_from_path,
    normalize_layer,
    normalize_subject,
)
from tools.corpus.source_types import normalize_source_type  # noqa: E402
from tools.corpus.log import get_logger, setup_logging  # noqa: E402
log = get_logger(__name__)


def _role_for(layer: object, value: object = None) -> str:
    """reference_role：沿用行内值；缺失或锁定层（L6/L3）按层默认值（0002 v1.5）。"""
    layer_key = normalize_layer(layer)
    role = str(value or "").strip()
    if role and layer_key not in reference_role_locked_layers():
        return role
    try:
        return reference_role_for_layer(layer_key)
    except KeyError:
        return role or "primary"


MANIFEST = _cfg.manifest_path()
STATES = ("raw", "parsed", "cleaned", "labeled", "quality", "ingest", "archived")

# sidecar/索引类文件不作为独立语料行（被 manifest_pointers 指向）
SIDECAR_MARKS = (
    "statpearls_index", "license_manifest", "metadata.jsonl", "_article_index",
    "_manifest.jsonl", "literature_manifest", "archive_manifest", "_qa_report",
    "_patrol_report", "_relabel_report", "_clean_report", "_TEMPLATE", "figures.jsonl",
    "spl_drugs.jsonl",     # L2 v2 药品级（层 manifest 的 path 指向）
    "spl_sections.jsonl",  # L2 v2 section 级 sidecar（sections_path 指向）
    "_v2_report.json",     # L2 v2 运行报告
)

# 组名 → corpus_id 前缀（兜底条目用）
GROUP_PREFIX = {
    **{f"l1_{s}": "L1-TEX" for s in (
        "anatomy", "microbiology", "pathology", "pharmacology", "pathophysiology",
        "biochemistry", "cell_biology", "biostatistics", "nutrition", "neuroscience",
        "physiology", "genetics", "immunology", "histology",
        "behavioral_medicine", "geriatrics", "imaging_anatomy")},
    "l2_spl": "L2-SPL", "l3_terminology": "L3", "l4_guidelines": "L4-GDL",
    "l4_statpearls": "L4-SP", "l4_clinical_textbook": "L4-CTB",
    "l5_literature": "L5-LIT", "l6_literature": "L6-LIT",
}

STATE_TOOLS = {"raw": "fetch", "parsed": "parse_pdf", "cleaned": "clean",
               "ingest": "clean", "archived": "archive_literature"}


def _now() -> str:
    return datetime.now(timezone(timedelta(hours=8))).isoformat()


def is_sidecar(path: str) -> bool:
    return any(k in path for k in SIDECAR_MARKS)


def _norm_id(s: str) -> str:
    import re
    return re.sub(r"_+", "_", re.sub(r"[^a-z0-9]+", "_", s.lower())).strip("_")


def _read_jsonl(path: Path) -> list[dict]:
    if not path.exists():
        return []
    return [json.loads(l) for l in path.read_text(encoding="utf-8").splitlines() if l.strip()]


def _state(path: str | None, sha: str | None, tool: str, ts: str) -> dict | None:
    if not path:
        return None
    return {"path": path, "sha256": sha, "tool": tool, "ts": ts}


_YEAR_RE = re.compile(r"^(\d{4})")


def _year_fields(source: dict) -> dict:
    """year/year_status 派生：抓取或手工确认的 4 位年份 → known；否则 unknown。

    规则（字段契约）：4 位年份或 YYYY-MM/YYYY-MM-DD → known；
    `unknown`/空 → unknown；显式 `not_applicable` → not_applicable。
    """
    raw = source.get("year")
    text = str(raw).strip() if raw is not None else ""
    if text.isdigit() and len(text) == 4:
        return {"year": int(text), "year_status": "known"}
    if text.lower() == "not_applicable":
        return {"year": None, "year_status": "not_applicable"}
    m = _YEAR_RE.match(text)
    if m and text.lower() != "unknown":
        return {"year": int(m.group(1)), "year_status": "known"}
    return {"year": None, "year_status": "unknown"}


def _license_status_fields(source: dict) -> dict:
    """license_status 复制/派生（对齐 _year_fields 先例，2026-10-23 双字段模型）。

    源行有合法物理值（known/demo）→ 复制（唯一 owner 原则，不重推导）；
    否则按 license 值派生（license_status_default：真实执照→known；
    unknown/All Rights Reserved→demo；空 license→known，空值异常由 patrol I-a 单独抓）。
    """
    st = source.get("license_status")
    if st in ("known", "demo"):
        return {"license_status": st}
    lic = str(source.get("license", "") or "")
    return {"license_status": license_status_default(lic)}


def derive_lifecycle(manifest_path: Path, corpus_root: Path) -> tuple[list[dict], dict]:
    """从五级索引派生全部 lifecycle 行。返回 (rows, stats)。"""
    m = json.loads(manifest_path.read_text(encoding="utf-8"))
    m_idx = {e["path"]: e for e in m["entries"]}
    ts = _now()
    rows: list[dict] = []
    covered: set[str] = set()  # 已生成行覆盖的 MANIFEST path

    def sha_of(path: str) -> str | None:
        return m_idx.get(path, {}).get("sha256")

    # ---- ② ingest/{组}/_manifest.jsonl（L1 教材三态 + 通用组单态）----
    for lm in sorted((corpus_root / "ingest").glob("*/_manifest.jsonl")):
        group = lm.parent.name
        if group == "l4_statpearls":
            continue  # ⑤ 从 statpearls_index 派生（信息更全）
        for r in _read_jsonl(lm):
            files = r.get("files")
            if files:  # L1 教材三态
                states = {
                    "raw": _state(files.get("raw"), sha_of(files.get("raw", "")), "fetch", ts),
                    "parsed": _state(files.get("parsed"), sha_of(files.get("parsed", "")),
                                     "parse_pdf", ts),
                    "cleaned": _state(files.get("cleaned"), sha_of(files.get("cleaned", "")),
                                      "clean_corpus", ts),
                    "ingest": _state(files.get("ingest"), sha_of(files.get("ingest", "")),
                                     "clean", ts),
                }
                raw, parsed = states["raw"], states["parsed"]
                if (raw and parsed and raw["sha256"] and raw["sha256"] == parsed["sha256"]
                        and Path(raw["path"]).suffix.lower() in {".md", ".txt"}):
                    parsed["tool"] = "text_copy"
                for v in files.values():
                    covered.add(v)
            else:  # 单态
                p = r.get("path", "")
                states = {"ingest": _state(p, sha_of(p), "fetch", ts)}
                covered.add(p)
            pointers = {"layer": f"ingest/{group}/_manifest.jsonl"}
            if r.get("sections_path"):
                pointers["sections"] = r["sections_path"]
            # G6：章节原件目录（raw/{group}/chapters）作为指针，不展开成独立语料行
            raw_chapters = (files or {}).get("raw_chapters")
            if raw_chapters:
                pointers["raw_chapters"] = raw_chapters
            row = {
                "corpus_id": r["corpus_id"],
                "layer": normalize_layer(r.get("layer", "")),
                "source_type": normalize_source_type(r.get("source_type", "")),
                "license": r.get("license", ""), "title": r.get("title", ""),
                "reference_role": r.get("reference_role", "primary"),
                "subject": normalize_subject(r.get("subject", group),
                                             r.get("layer", ""), group,
                                             r.get("source_type", "")),
                "status": "active", "states": states,
                "manifest_pointers": pointers,
            }
            # L1 书级层账不含年份。只从总账同一入库路径取值，不按书名猜测。
            year_source = r
            if files and row["layer"] == "L1" and "year" not in r:
                year_source = m_idx.get(files.get("ingest"), {})
            row.update(_year_fields(year_source))
            row.update(_license_status_fields(r))
            for key in ("set_id", "edition", "sections_path", "section_count",
                        "section_types", "safety_section_types", "version_date"):
                if r.get(key) is not None:
                    row[key] = r[key]
            rows.append(row)

    # ---- ③ 文献层 manifest（单态合并；L5/L6 文件名不同，按层取）----
    for layer_key, id_prefix, lit_name in (
        ("l5", "L5-LIT", "literature_manifest.jsonl"),
        ("l6", "L6-LIT", "literature_l6_manifest.jsonl"),
    ):
        lit = corpus_root / _cfg.rel(f"{layer_key}_literature") / lit_name
        for r in _read_jsonl(lit):
            p = r.get("path", "")
            lic3 = r.get("license") or m_idx.get(p, {}).get("license", "")
            rows.append({
                "corpus_id": r.get("corpus_id") or f"{id_prefix}-{r['pmcid']}",
                "layer": "L5" if layer_key == "l5" else "L6",
                "source_type": "review" if layer_key == "l5" else "frontier",
                "license": lic3,
                "title": r.get("title", ""),
                "reference_role": _role_for(
                    "L5" if layer_key == "l5" else "L6", r.get("reference_role")),
                "subject": r.get("primary_disease", ""),
                **_year_fields(r),
                **_license_status_fields({**r, "license": lic3}),
                "status": "active",
                "states": {"ingest": _state(p, sha_of(p), "fetch_literature", ts)},
                "manifest_pointers": {"layer": f"ingest/{layer_key}_literature/{lit_name}"},
                **({"updated_at": r["updated_at"]} if r.get("updated_at") else {}),
            })
            covered.add(p)

    # ---- ④ 归档 manifest（双 sha256，append-only 历史行）----
    for layer_key, id_prefix in (("l5", "L5-LIT"), ("l6", "L6-LIT")):
        arc_dir = corpus_root / _cfg.rel(f"{layer_key}_archive")
        for r in _read_jsonl(arc_dir / "archive_manifest.jsonl"):
            rows.append({
                "corpus_id": r.get("corpus_id") or f"{id_prefix}-{r['pmcid']}",
                "layer": "L5" if layer_key == "l5" else "L6",
                "source_type": "review" if layer_key == "l5" else "frontier",
                "license": "", "title": r.get("title", ""),
                "reference_role": _role_for(
                    "L5" if layer_key == "l5" else "L6", r.get("reference_role")),
                "subject": r.get("spectrum", ""),
                **_year_fields(r),
                **_license_status_fields(r),
                "status": "archived",
                "states": {
                    "ingest": _state(r.get("origin_path"), r.get("sha256_before"),
                                     "fetch_literature", r.get("archived_at", ts)),
                    "archived": {
                        "path": r.get("archive_path"),
                        "sha256_before": r.get("sha256_before"),
                        "sha256_after": r.get("sha256_after"),
                        "tool": "archive_literature", "ts": r.get("archived_at", ts),
                    },
                },
                "manifest_pointers": {"archive": f"{_cfg.rel(layer_key + '_archive')}/archive_manifest.jsonl"},
            })

    # ---- ⑤ StatPearls（versions 三态）----
    sp_idx = corpus_root / "raw" / "l4_statpearls" / "statpearls_index.jsonl"
    for r in _read_jsonl(sp_idx):
        v = r.get("versions", {})
        rows.append({
            "corpus_id": f"L4-SP-{r['bookid']}",
            "layer": "L4", "source_type": "clinical_reference",
            "license": r.get("license", ""), "title": r.get("title", ""),
            "reference_role": "primary",
            "subject": "clinical_reference",
            **_year_fields(r),
            **_license_status_fields(r),
            "status": "active",
            "states": {
                "raw": _state(v.get("raw", {}).get("path"), v.get("raw", {}).get("sha256"), "fetch_statpearls", ts),
                "cleaned": _state(v.get("clean", {}).get("path"), v.get("clean", {}).get("sha256"), "clean_statpearls", ts),
                "ingest": _state(v.get("ingest", {}).get("path"), v.get("ingest", {}).get("sha256"), "clean_statpearls", ts),
            },
            "manifest_pointers": {"layer": "raw/l4_statpearls/statpearls_index.jsonl"},
        })
        for ver in v.values():
            covered.add(ver.get("path", ""))

    # ---- ⑥ MANIFEST 兜底（未被覆盖的非 sidecar 条目）----
    # 跳过两类「已归属他人」的路径：
    #   - archive/：已由 ④ 派生为 archived 行，兜底会造出重复的 active 行；
    #   - raw/*/chapters/：G6 归并后的章节原件，归属到书级 corpus 的
    #     manifest_pointers.raw_chapters，不应各自成一条语料（否则 corpus_id 冲突重现）。
    for path, e in sorted(m_idx.items()):
        if path in covered or is_sidecar(path) or path.startswith("archive/"):
            continue
        if "/chapters/" in path:
            continue
        parts = path.split("/")
        group = parts[1] if len(parts) > 2 else ""
        prefix = GROUP_PREFIX.get(group, "CORP")
        state_name = parts[0] if parts[0] in STATE_TOOLS else "ingest"
        row = {
            "corpus_id": f"{prefix}-{_norm_id(Path(path).stem)}",
            "layer": normalize_layer(e.get("layer", "")),
            "source_type": normalize_source_type(e.get("source_type", "")),
            "license": e.get("license", ""), "title": e.get("title", Path(path).stem),
            "reference_role": _role_for(
                e.get("layer", ""), e.get("reference_role")),
            "subject": normalize_subject(e.get("subject", group),
                                         e.get("layer", ""), group_from_path(path),
                                         e.get("source_type", "")),
            **_year_fields(e),
            **_license_status_fields(e),
            "status": "active",
            "states": {state_name: _state(path, e.get("sha256"), STATE_TOOLS.get(state_name, "fetch"), ts)},
            "manifest_pointers": {"total": f"docs/MANIFEST.json#{path}"},
        }
        if e.get("set_id"):
            row["set_id"] = e["set_id"]
        rows.append(row)

    # ---- 物理丢失检查 ----
    deleted = 0
    for r in rows:
        st = r["states"]
        if r["status"] == "archived":
            main_path = (st.get("archived") or {}).get("path")
        else:
            main_path = (st.get("ingest") or st.get("raw") or {}).get("path") if st else None
            if main_path is None:
                main_path = (st.get("archived") or {}).get("path")
        if main_path and not (corpus_root / main_path).exists():
            r["status"] = "deleted"
            deleted += 1

    stats = {"rows": len(rows), "deleted": deleted,
             "groups": sorted({r["subject"] for r in rows if r.get("subject")})}
    return rows, stats


def merge_rows(old_rows: list[dict], new_rows: list[dict]) -> list[dict]:
    """append-only 合并：按 corpus_id，新行字段覆盖、新 states 覆盖同名态、旧行独有态保留。

    兼容 F17：inbox 首记 raw 用的 corpus_id（PDF stem）与层 manifest 派生的
    corpus_id（ingest stem，带 `_clean` 后缀）不一致时，按 state path 归并到
    派生 ID，避免同一文件出现两行。
    """
    by_id = {r["corpus_id"]: r for r in old_rows}
    path_to_id: dict[str, str] = {}
    for r in old_rows:
        for st in (r.get("states") or {}).values():
            p = (st or {}).get("path")
            if p:
                path_to_id[p] = r["corpus_id"]
    absorbed: set[str] = set()
    for nr in new_rows:
        old = by_id.get(nr["corpus_id"])
        if old is None:
            for st in (nr.get("states") or {}).values():
                p = (st or {}).get("path")
                oid = path_to_id.get(p or "")
                if oid and oid != nr["corpus_id"]:
                    old = by_id.get(oid)
                    if old is not None:
                        absorbed.add(oid)
                        break
        if old is None:
            by_id[nr["corpus_id"]] = nr
        else:
            merged_states = {**old.get("states", {}), **nr.get("states", {})}
            merged = {**old, **nr, "states": merged_states}
            # 新收件记录带原件哈希。兼容早期未记哈希的记录。
            prior = (old.get("states") or {}).get("raw") or {}
            current = (nr.get("states") or {}).get("raw") or {}
            source = (old.get("manifest_pointers") or {}).get("raw_source")
            if prior.get("sha256"):
                same_version = prior["sha256"] == current.get("sha256")
            else:
                same_version = prior.get("tool") == "ingest_inbox"
            if (source and current.get("path") and current["path"] == prior.get("path")
                    and same_version):
                merged["manifest_pointers"] = {"raw_source": source, **nr.get("manifest_pointers", {})}
                if prior.get("tool") == "ingest_inbox":
                    merged_states["raw"] = {**current, "tool": prior["tool"], "ts": prior["ts"]}
            by_id[nr["corpus_id"]] = merged
    return [r for cid, r in by_id.items() if cid not in absorbed]


def _index_path(corpus_root: Path) -> Path:
    return corpus_root / "lifecycle_index.jsonl"


def publish_text(path: Path, text: str) -> None:
    """同目录内写完再替换。失败保留旧文件，供收件箱重试。"""
    with tempfile.NamedTemporaryFile(dir=path.parent, prefix="_inbox-", delete=False) as handle:
        temp = Path(handle.name)
        try:
            handle.write(text.encode("utf-8"))
            handle.close()
            temp.replace(path)
        finally:
            temp.unlink(missing_ok=True)


def lifecycle_by_id(corpus_root: Path) -> dict[str, dict]:
    """收件箱在移动前核对既有篇号。"""
    return {row["corpus_id"]: row for row in _read_jsonl(_index_path(corpus_root))}


def register_raw(corpus_root: Path, corpus_id: str, path: str, license_: str,
                 title: str, source_url: str, year: str,
                 layer: str = "", source_type: str = "", *,
                 reference_role: str = "", subject: str = "") -> None:
    """F1 消费：向 lifecycle_index.jsonl 追加/更新 raw 态行（幂等，corpus_id 去重）。

    人为添加文件首次探查即记 raw；后续管线各态由 build_lifecycle_index 派生覆盖。
    """
    idx = _index_path(corpus_root)
    rows = _read_jsonl(idx)
    ts = _now()
    original = corpus_root / path
    digest = None
    if original.is_file():
        with original.open("rb") as f:
            digest = hashlib.file_digest(f, "sha256").hexdigest()
    hit = next((r for r in rows if r["corpus_id"] == corpus_id), None)
    if hit is None:
        rows.append({
            "corpus_id": corpus_id,
            "layer": normalize_layer(layer),
            "source_type": normalize_source_type(source_type),
            "license": license_, "title": title,
            "reference_role": _role_for(layer, reference_role),
            "subject": normalize_subject(subject, layer, group_from_path(path), source_type),
            "status": "active",
            "states": {"raw": {"path": path, "sha256": digest, "tool": "ingest_inbox", "ts": ts}},
            "manifest_pointers": {"raw_source": source_url},
            **_year_fields({"year": year}),
            **_license_status_fields({"license": license_}),
        })
    else:
        hit["states"]["raw"] = {"path": path, "sha256": digest, "tool": "ingest_inbox", "ts": ts}
    idx.parent.mkdir(parents=True, exist_ok=True)
    publish_text(idx, "".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows))


def normalize_rows(rows: list[dict]) -> None:
    """对合并后的 lifecycle 行做幂等归一（旧 append-only 行也覆盖）。

    - layer/subject/source_type 英文枚举；
    - year/year_status 按 year 派生；
    - license_status 复制/派生（合法状态下派生值 == 物理值，2026-10-23）；
    - L2 缺 set_id 时从 corpus_id（L2-SPL-{set_id}）回填。
    """
    for r in rows:
        r["layer"] = normalize_layer(r.get("layer", ""))
        r["source_type"] = normalize_source_type(r.get("source_type", ""))
        r["subject"] = normalize_subject(r.get("subject", ""), r["layer"], "",
                                          r["source_type"])
        r["reference_role"] = _role_for(r["layer"], r.get("reference_role"))
        r.update(_year_fields(r))
        r.update(_license_status_fields(r))
        if r["layer"] == "L2" and not r.get("set_id"):
            cid = str(r.get("corpus_id", ""))
            if cid.startswith("L2-SPL-"):
                r["set_id"] = cid[len("L2-SPL-"):]


def main() -> None:
    ap = argparse.ArgumentParser(description="F6 生成/更新 lifecycle 溯源总线")
    ap.add_argument("--corpus", default=str(_cfg.corpus_root()))
    a = ap.parse_args()
    corpus_root = Path(a.corpus)

    new_rows, stats = derive_lifecycle(MANIFEST, corpus_root)
    old_rows = _read_jsonl(_index_path(corpus_root))
    rows = merge_rows(old_rows, new_rows)
    normalize_rows(rows)
    out = _index_path(corpus_root)
    out.write_text(
        "\n".join(json.dumps(r, ensure_ascii=False) for r in rows) + "\n",
        encoding="utf-8",
    )
    log.info(f"[F6] lifecycle_index.jsonl：派生 {stats['rows']} 行，合并后 {len(rows)} 行"
          f"（物理丢失标 deleted {stats['deleted']}）")
    log.info(f"[F6] 组覆盖：{', '.join(stats['groups'][:20])}...")


if __name__ == "__main__":
    setup_logging()
    sys.exit(main())
