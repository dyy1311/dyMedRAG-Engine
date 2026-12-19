#!/usr/bin/env python3
"""batch_parse_spl.py — L2 SPL 批量解析驱动（DailyMed zip 套 zip，schema v2）

v1（`spl_records.jsonl`）已于 2026-10-22 退役：v2 全量替换完成，层 manifest 与
lifecycle 均以 `spl_drugs.jsonl` 为准；不再保留回滚通道。

schema v2（0006）：
  第一遍只取 set_id 选最终文档（后处理包/后见覆盖）；
  第二遍解析选中文档，section 流式写盘：
  spl_drugs.jsonl    一药一行（entity_ids/entity_keys/section_types/version_date）
  spl_sections.jsonl 一 section 一行（section_type/code/title/父子/正文/text_hash）
  _manifest.jsonl    层 manifest（path=spl_drugs.jsonl + sections_path/section_count/
                     section_types/safety_section_types）
  _v2_report.json    运行报告（文档/section/坏 XML/重复 set_id/覆盖率）

处理顺序（保证增量覆盖基线）：
  ① dm_spl_release_*（full 基线，按文件名序）
  ② (dm|dailymed)_spl_daily_update_*（按包日期升序——后发布的覆盖先发布的）
  ③ 其他包（monthly 对账等，按文件名序）

零解压落盘：17.7GB 源包不复制不解压，磁盘只新增 JSONL 产物。

用法：
  python tools/corpus/parse/batch_parse_spl.py               # 全量（默认扫 raw/l2_spl）
  python tools/corpus/parse/batch_parse_spl.py --zips a.zip b.zip
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sys
import zipfile
from collections import Counter
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT))

from tools.corpus import config as _cfg  # noqa: E402
from tools.corpus.parse.parse_spl_v2 import parse_spl_meta, parse_spl_v2  # noqa: E402
from tools.corpus.parse.spl_section_map import SAFETY_TYPES  # noqa: E402
from tools.corpus.parse.spl_zip import bundle_order, iter_xml  # noqa: E402
from tools.corpus.log import get_logger, setup_logging  # noqa: E402
log = get_logger(__name__)


def _write_jsonl(path: Path, rows: list[dict]) -> None:
    path.write_text(
        "\n".join(json.dumps(r, ensure_ascii=False) for r in rows) + "\n",
        encoding="utf-8",
    )


def _dump(obj: dict) -> str:
    """section 流式写盘用紧凑 JSON（2.46M 行，节省磁盘/IO）。"""
    return json.dumps(obj, ensure_ascii=False, separators=(",", ":"))


def batch_parse_v2(zip_paths: list[Path], out_dir: Path) -> dict:
    """L2 v2：两遍扫描 + 流式 section。

    第一遍只取 set_id 选最终文档（后处理包/后见覆盖）；第二遍解析选中文档，
    section 逐行写临时文件，药品/manifest 行仅 5.5 万条驻留内存。
    输出 spl_drugs.jsonl / spl_sections.jsonl / _manifest.jsonl / _v2_report.json。
    """
    out_dir.mkdir(parents=True, exist_ok=True)
    zips = sorted(zip_paths, key=bundle_order)

    # ---- 第一遍：set_id → (zip, 包内序号)，后见覆盖 ----
    selected: dict[str, tuple[str, int]] = {}
    valid_docs = skipped = bad_bundles = 0
    bad_zip_names: set[str] = set()
    for zp in zips:
        try:
            for i, (_name, data) in enumerate(iter_xml(zp)):
                meta = parse_spl_meta(data)
                if not meta:
                    skipped += 1
                    continue
                valid_docs += 1
                selected[meta["set_id"]] = (str(zp), i)
        except (zipfile.BadZipFile, EOFError, OSError) as e:
            log.warning(f"[warn] 跳过损坏/未完成包: {zp.name}（{type(e).__name__}）")
            bad_bundles += 1
            bad_zip_names.add(str(zp))
    duplicates = valid_docs - len(selected)

    # ---- 第二遍：选中文档流式写 section ----
    drugs: dict[str, dict] = {}
    manifests: dict[str, dict] = {}
    section_type_counts: Counter = Counter()
    safety_sections: Counter = Counter()
    safety_empty: Counter = Counter()
    content_sections = empty_text = total_sections = second_skipped = 0

    tmp_drugs = out_dir / "spl_drugs.jsonl.tmp"
    tmp_sections = out_dir / "spl_sections.jsonl.tmp"
    tmp_manifest = out_dir / "_manifest.jsonl.tmp"
    tmp_report = out_dir / "_v2_report.json.tmp"
    tmps = [tmp_drugs, tmp_sections, tmp_manifest, tmp_report]

    try:
        with open(tmp_sections, "w", encoding="utf-8") as sf:
            for zp in zips:
                if str(zp) in bad_zip_names:
                    continue
                try:
                    for i, (_name, data) in enumerate(iter_xml(zp)):
                        drug, sections = parse_spl_v2(data)
                        if not drug:
                            second_skipped += 1
                            continue
                        sid = drug["set_id"]
                        if selected.get(sid) != (str(zp), i):
                            continue
                        if sid in drugs:   # 防御：同 set_id 只保留选中文档
                            continue
                        drug["source_zip"] = zp.name
                        section_ids = [s["section_id"] for s in sections]
                        if len(set(section_ids)) != len(section_ids):
                            raise ValueError(f"section_id 冲突: {sid}")

                        drugs[sid] = drug
                        for s in sections:
                            sf.write(_dump(s) + "\n")
                            total_sections += 1
                            section_type_counts[s["section_type"]] += 1
                            if s["is_safety"]:
                                safety_sections[s["section_type"]] += 1
                            if s["section_type"] in SAFETY_TYPES and not s["text"]:
                                safety_empty[s["section_type"]] += 1
                            if s["is_content"]:
                                content_sections += 1
                            if not s["text"]:
                                empty_text += 1

                        manifests[sid] = {
                            "corpus_id": drug["corpus_id"],
                            "layer": "L2",
                            "source_type": "drug_label",
                            "title": drug["drug_name"] or sid,
                            "license": "U.S. Government Work",
                            "license_status": "known",
                            "subject": "drug_label",
                            "reference_role": "primary",
                            "year": drug["year"] if drug["year"] is not None else "unknown",
                            "year_status": drug["year_status"],
                            "path": "ingest/l2_spl/spl_drugs.jsonl",
                            "sections_path": "ingest/l2_spl/spl_sections.jsonl",
                            "section_count": len(sections),
                            "section_types": drug["section_types"],
                            "safety_section_types": drug["safety_section_types"],
                            "version_date": drug["version_date"],
                            "source_zip": drug["source_zip"],
                            "set_id": sid,
                        }
                except (zipfile.BadZipFile, EOFError, OSError) as e:
                    log.warning(f"[warn] 第二遍跳过损坏包: {zp.name}（{type(e).__name__}）")
                    bad_bundles += 1

        _write_jsonl(tmp_drugs, [drugs[sid] for sid in sorted(drugs)])
        _write_jsonl(tmp_manifest, [manifests[sid] for sid in sorted(manifests)])

        safety_docs: Counter = Counter()
        for d in drugs.values():
            for t in d["safety_section_types"]:
                safety_docs[t] += 1
        report = {
            "generated_at": datetime.now(timezone(timedelta(hours=8))).isoformat(),
            "documents": len(drugs),
            "sections": total_sections,
            "content_sections": content_sections,
            "empty_text_sections": empty_text,
            "section_type_counts": dict(sorted(section_type_counts.items())),
            "safety_coverage": {
                t: {"docs": safety_docs[t], "sections": safety_sections[t],
                    "empty": safety_empty[t]}
                for t in SAFETY_TYPES
            },
            "skipped_xml": skipped,
            "second_pass_skipped": second_skipped,
            "bad_bundles": bad_bundles,
            "duplicates": duplicates,
            "active_ingredients_docs": sum(1 for d in drugs.values() if d["active_ingredients"]),
            "unii_docs": sum(1 for d in drugs.values() if d["entity_ids"]["unii"]),
            "version_date_known": sum(1 for d in drugs.values() if d["version_date"] != "unknown"),
        }
        tmp_report.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n",
                              encoding="utf-8")

        for tmp, final in (
            (tmp_drugs, out_dir / "spl_drugs.jsonl"),
            (tmp_sections, out_dir / "spl_sections.jsonl"),
            (tmp_manifest, out_dir / "_manifest.jsonl"),
            (tmp_report, out_dir / "_v2_report.json"),
        ):
            os.replace(tmp, final)
    except Exception:
        for p in tmps:
            p.unlink(missing_ok=True)
        raise

    stats = {
        "documents": len(drugs),
        "sections": total_sections,
        "content_sections": content_sections,
        "skipped": skipped,
        "second_pass_skipped": second_skipped,
        "bad_bundles": bad_bundles,
        "duplicates": duplicates,
        "bundles": len(zip_paths),
    }
    log.info(f"[F18] v2 解析 {len(zip_paths)} 个包：{stats['documents']} 药品、"
          f"{stats['sections']} section（正文 {stats['content_sections']}）、"
          f"坏 XML {skipped}、坏包 {bad_bundles}、重复 set_id {duplicates} → {out_dir}")
    return stats


def main() -> None:
    ap = argparse.ArgumentParser(description="F13/F18 DailyMed SPL 批量解析")
    ap.add_argument("--zips", nargs="*", help="指定分包 zip；默认扫 raw/l2_spl/spl/*.zip")
    ap.add_argument("--corpus", default=str(_cfg.corpus_root()))
    a = ap.parse_args()
    corpus = Path(a.corpus)

    if a.zips:
        zips = [Path(z) for z in a.zips]
    else:
        base = corpus / _cfg.rel("l2_spl")
        # 兼容历史落点：daily 包可能放在 raw/l2_spl/ 或 raw/l2_spl/spl/
        zips = sorted(set(base.glob("*.zip")) | set((base / "spl").glob("*.zip")))
    if not zips:
        log.info("[F13] 无待解析 zip")
        return
    out_dir = corpus / "ingest" / "l2_spl"   # 七态目录名与组名为结构约定（附录 C state_dirs）
    batch_parse_v2(zips, out_dir)


if __name__ == "__main__":
    setup_logging()
    sys.exit(main())
