#!/usr/bin/env python3
"""build_layer_manifests.py — 各 ingest 学科组生成层 manifest（G3，附录 B 语义账本）

层 manifest：每个 ingest/{组}/ 一份 _manifest.jsonl，位置即 scope；
corpus_id 主键（自然键前缀化，附录 B.2）、文档级粒度。

范围（本工具）：
  - ingest/l1_{anatomy,...}: 每本教材一行（files 关联 raw/parsed/ingest 三态）
  - ingest/l1_biochemistry、l1_cell_biology：作品级一行（原件在 raw/{组}/chapters/）
  - ingest/l3_terminology：每文件一行（L3-MESH / L3-ICD 前缀）
  - ingest/l4_guidelines：每册一行（cardiology 归并后仅 EAU）
  - ingest/l4_clinical_textbook：每部一行（含 cardiology 归并书 + 二本 demo 教材）
  - ingest/l4_statpearls：从 statpearls_index.jsonl 派生（bookid 文档级）
  - 跳过：l5/l6_literature（已有 literature_manifest.jsonl）、6 个预留空学科

用法：
  python tools/corpus/manifest/build_layer_manifests.py          # 全部组
  python tools/corpus/manifest/build_layer_manifests.py --verify  # 比对条目数、篇号、许可和特批状态
"""
from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT))

from tools.corpus import config as _cfg  # noqa: E402
from tools.corpus.field_contract import license_status_default, norm_id  # noqa: E402
from tools.corpus.metadata import normalize_subject  # noqa: E402
from tools.corpus.source_types import normalize_source_type  # noqa: E402
from tools.corpus.log import get_logger, setup_logging  # noqa: E402
log = get_logger(__name__)


CORPUS = _cfg.corpus_root()
MANIFEST = _cfg.manifest_path()
RESERVED = {
    "l1_biostatistics", "l1_nutrition", "l1_neuroscience",
    "l1_behavioral_medicine", "l1_geriatrics", "l1_imaging_anatomy",
}
SKIP = {"l5_literature", "l6_literature"}  # 已有 literature_manifest.jsonl


def l3_id_prefix(rel: str, default: str = "L3") -> str:
    """L3 文件路径 → corpus_id 前缀。按源目录判断，避免互相误伤。"""
    low = rel.replace("\\", "/").casefold()
    if "/mesh/" in low or low.endswith("/mesh"):
        return "L3-MESH"
    if "/icd11/" in low or "/icd/" in low:
        return "L3-ICD"
    if "/wikidata/" in low:
        return "L3-WD"
    if "/hpo/" in low:
        return "L3-HPO"
    if "/umls/" in low:
        return "L3-UMLS"
    return default


def load_manifest_index() -> dict[str, dict]:
    """MANIFEST 条目索引：相对路径（精确）+ 文件名小写 stem（宽松）双键。

    同名文件可能分属不同学科（如 `02_InfoPage.txt` 同时存在于 l1_biochemistry /
    l1_cell_biology / l4_guidelines/cardiology），若只用文件名作键会互相覆盖，
    导致 title/license 串组。故按 `entry["path"].lower()` 建精确键优先命中。
    """
    m = json.loads(MANIFEST.read_text(encoding="utf-8"))
    idx: dict[str, dict] = {}
    for e in m["entries"]:
        path = e["path"]
        idx[path.lower()] = e  # 精确键：完整相对路径
        stem = re.sub(r"_cc-by[\w.-]*$", "", Path(path).stem.lower()).strip("_")
        idx[stem] = e  # 宽松键：同书 raw/parsed/clean 共享
        idx[Path(path).name.lower()] = e
    return idx


def meta_for(name: str, midx: dict[str, dict], rel: str | None = None) -> dict:
    """从 MANIFEST 索引查找同书条目（精确路径优先，宽松 stem 兜底）。

    返回 title/license/license_status/reference_role/source_type；source_type 优先取
    MANIFEST 的真实值，取不到时由调用方默认值兜底（避免把指南组里的教科书误标为
    指南）。license_status 从 MANIFEST 条目复制（唯一 owner 原则），取不到时按
    license 值派生（license_status_default）。
    """
    e = midx.get(rel.lower()) if rel else None
    if e is None:
        stem = re.sub(r"_cc-by[\w.-]*$", "", Path(name).stem.lower()).strip("_")
        stem = re.sub(r"\.clean$", "", stem)  # clean.md 与 raw/parsed 同书匹配
        e = midx.get(stem) or midx.get(Path(name).name.lower())
    if e:
        lic = e.get("license", "unknown")
        return {"title": e.get("title", ""), "license": lic,
                "license_status": e.get("license_status") or license_status_default(lic),
                "reference_role": e.get("reference_role", "primary"),
                "source_type": e.get("source_type", "")}
    return {"title": Path(name).stem, "license": "unknown",
            "license_status": "demo",  # 无 MANIFEST 溯源的兜底 = 受限值 unknown 的派生
            "reference_role": "primary", "source_type": ""}


def _book_source(folder: Path, pattern: str, book: Path, book_stems: set[str]) -> Path | None:
    """先找同名作品。旧库的前缀匹配只能用未归属其它作品的唯一候选。"""
    stem = book.stem.removesuffix(".clean")
    exact, partial = [], []
    for path in folder.rglob(pattern):
        if not path.is_file() or path.name.lower().endswith(".meta.json"):
            continue
        if pattern == "*.md" and path.name.endswith(".clean.md"):
            continue
        name = path.stem.removesuffix(".clean")
        if name == stem:
            exact.append(path)
        elif name not in book_stems and (book.stem[:20] in path.stem or path.stem[:20] in book.stem):
            partial.append(path)
    matches = exact or partial
    return matches[0] if len(matches) == 1 else None


def build_l1_textbook(group: str, midx: dict[str, dict]) -> list[dict]:
    """L1 教材组：每本教材一行，files 关联三态（raw/parsed/ingest）。支持子目录书册。"""
    ing_dir = CORPUS / "ingest" / group
    rows = []
    # ingest 态文件（clean.md；pathophysiology 等在 book 子目录）
    ing_files = [f for f in sorted(ing_dir.rglob("*.clean.md"))]
    ing_files += [f for f in sorted(ing_dir.rglob("*.md"))
                  if not f.name.endswith(".clean.md")]  # 无 clean 版时 md 即终版
    book_stems = {f.stem.removesuffix(".clean") for f in ing_files}
    for f in ing_files:
        rel_ing = f.relative_to(CORPUS).as_posix()
        stem = f.name
        meta = meta_for(stem, midx, rel_ing)
        files = {"ingest": rel_ing}
        raw_dir = CORPUS / "raw" / group
        for state, pattern in (("raw", "*"), ("parsed", "*.md"), ("cleaned", "*.clean.md")):
            src = _book_source(CORPUS / state / group, pattern, f, book_stems)
            if src is None:
                continue
            rel = src.relative_to(CORPUS).as_posix()
            files[state] = rel
            if state == "raw":
                original = meta_for(src.name, midx, rel)
                meta.update({k: v for k, v in original.items()
                             if v and meta.get(k) in ("", "unknown", Path(stem).stem)})
        # G6：核并章节原件（raw/{group}/chapters/）随书关联，保留逐章溯源
        chapters_dir = raw_dir / "chapters" if raw_dir.exists() else None
        if chapters_dir and chapters_dir.is_dir():
            n = len(list(chapters_dir.glob("*.txt")))
            if n:
                files["raw_chapters"] = f"raw/{group}/chapters"
        rows.append({
            "corpus_id": f"L1-TEX-{norm_id(stem)}",
            "layer": "L1", "source_type": "textbook",
            "title": meta["title"], "license": meta["license"],
            "license_status": meta["license_status"],
            "reference_role": meta.get("reference_role", "primary"),
            "subject": group, "files": files,
        })
    return rows


def _chapters_book_key(chapters_dir: Path) -> str:
    """章节目录的 `# Book:` 书名 → norm_id（用于把 chapters/ 关联到对应作品行）。"""
    for p in sorted(chapters_dir.glob("*.txt"))[:3]:
        m = re.search(r"^#\s*Book:\s*(.+?)\s*\|\s*License:",
                      p.read_text(encoding="utf-8", errors="ignore")[:2000], re.MULTILINE)
        if m:
            return norm_id(m.group(1))
    return ""


def build_from_dir(group: str, id_prefix: str, layer: str,
                   source_type: str, subject: str, midx: dict[str, dict]) -> list[dict]:
    """通用组：组内每个文件一行（作品/册级文档，递归子目录）。

    人为导入（raw/parsed/cleaned 存在同名文件）→ 记录 files 四态，不得合并态；
    脚本合并态/术语文件 → 保持单态 path；作品级归并书额外记录 files.raw_chapters。
    """
    ing_dir = CORPUS / "ingest" / group
    chapters_dir = CORPUS / "raw" / group / "chapters"
    chapters_key = _chapters_book_key(chapters_dir) if chapters_dir.is_dir() else ""
    rows = []
    for f in sorted(ing_dir.rglob("*")):
        if not f.is_file() or f.name.startswith("_"):
            continue
        rel = f.relative_to(CORPUS).as_posix()
        stem = f.stem[:-6] if f.stem.endswith(".clean") else f.stem
        files = {"ingest": rel}
        for state, pattern in (("raw", "*"), ("parsed", "*.md"), ("cleaned", "*.clean.md")):
            sdir = CORPUS / state / group
            if not sdir.exists():
                continue
            for c in sorted(sdir.rglob(pattern)):
                if not c.is_file() or c.name.startswith("_"):
                    continue
                if "chapters" in c.relative_to(sdir).parts:
                    continue
                cstem = c.stem[:-6] if c.stem.endswith(".clean") else c.stem
                if cstem == stem:
                    files[state] = c.relative_to(CORPUS).as_posix()
                    break
        if chapters_key and chapters_key == norm_id(stem):
            files["raw_chapters"] = f"raw/{group}/chapters"
        m = meta_for(f.name, midx, rel)
        prefix = l3_id_prefix(rel, id_prefix) if layer == "L3" else id_prefix
        st_key = normalize_source_type((m or {}).get("source_type") or source_type)
        row = {
            "corpus_id": f"{prefix}-{norm_id(f.stem)}",
            "layer": layer,
            "source_type": st_key,
            "title": (m or {}).get("title", f.stem),
            "license": (m or {}).get("license", "unknown"),
            "license_status": (m or {}).get(
                "license_status") or license_status_default((m or {}).get("license", "unknown")),
            "reference_role": (m or {}).get("reference_role", "primary"),
            "subject": normalize_subject(subject, layer, group, st_key),
        }
        if len(files) > 1:
            row["files"] = files
        else:
            row["path"] = rel
        rows.append(row)
    return rows


def build_statpearls() -> list[dict]:
    """StatPearls：从 statpearls_index.jsonl 派生（bookid 文档级）。"""
    idx = CORPUS / "raw" / "l4_statpearls" / "statpearls_index.jsonl"
    rows = []
    for line in idx.read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        r = json.loads(line)
        ing = r.get("versions", {}).get("ingest", {})
        year = r.get("year")
        year_txt = str(year).strip() if year is not None else ""
        rows.append({
            "corpus_id": f"L4-SP-{r['bookid']}",
            "layer": "L4", "source_type": "clinical_reference",
            "title": r.get("title", ""), "license": r.get("license", "unknown"),
            "license_status": r.get("license_status") or license_status_default(r.get("license", "unknown")),
            "year": year,
            "year_status": "known" if (year_txt.isdigit() and len(year_txt) == 4) else "unknown",
            "reference_role": "primary",
            "status": r.get("status"),
            "audience": r.get("audience"),
            "subject": "clinical_reference",
            "path": ing.get("path", ""),
        })
    return rows


GROUP_BUILDERS = {
    "l1_anatomy": lambda m: build_l1_textbook("l1_anatomy", m),
    "l1_microbiology": lambda m: build_l1_textbook("l1_microbiology", m),
    "l1_pathology": lambda m: build_l1_textbook("l1_pathology", m),
    "l1_pharmacology": lambda m: build_l1_textbook("l1_pharmacology", m),
    "l1_physiology": lambda m: build_l1_textbook("l1_physiology", m),
    "l1_immunology": lambda m: build_l1_textbook("l1_immunology", m),
    "l1_biostatistics": lambda m: build_l1_textbook("l1_biostatistics", m),
    "l1_nutrition": lambda m: build_l1_textbook("l1_nutrition", m),
    "l1_neuroscience": lambda m: build_l1_textbook("l1_neuroscience", m),
    "l1_histology": lambda m: build_l1_textbook("l1_histology", m),
    "l1_genetics": lambda m: build_l1_textbook("l1_genetics", m),
    "l1_pathophysiology": lambda m: build_l1_textbook("l1_pathophysiology", m),
    # G6：LibreTexts 两本已由 merge_chapter_files 归并为书级，与其余 L1 同规则
    "l1_biochemistry": lambda m: build_l1_textbook("l1_biochemistry", m),
    "l1_cell_biology": lambda m: build_l1_textbook("l1_cell_biology", m),
    "l3_terminology": lambda m: build_from_dir(
        "l3_terminology", "L3", "L3", "terminology", "terminology", m),
    "l4_guidelines": lambda m: build_from_dir(
        "l4_guidelines", "L4-GDL", "L4", "guideline", "clinical_guideline", m),
    "l4_clinical_textbook": lambda m: build_from_dir(
        "l4_clinical_textbook", "L4-CTB", "L4", "textbook", "clinical_textbook", m),
    "l4_statpearls": lambda m: build_statpearls(),
}


def _license_pairs(rows: list[dict]) -> dict[str, tuple]:
    """按篇比对许可事实与治理状态，识别篇号未变的陈旧清单。"""
    return {str(r.get("corpus_id") or ""): (r.get("license"), r.get("license_status"))
            for r in rows}


def main(argv: list[str] | None = None) -> None:
    ap = argparse.ArgumentParser(description="生成/校验层 manifest")
    ap.add_argument("--verify", action="store_true",
                    help="校验条目数、篇号、许可和特批状态，不写文件")
    a = ap.parse_args(argv)
    midx = load_manifest_index()
    total = 0
    problems = 0
    for group, builder in sorted(GROUP_BUILDERS.items()):
        out = CORPUS / "ingest" / group / "_manifest.jsonl"
        # 单层首装无需给未安装的组建目录或预备其它层的索引。
        if not out.parent.exists():
            continue
        if (group == "l4_statpearls" and not any(out.parent.iterdir())
                and not (CORPUS / "raw" / group / "statpearls_index.jsonl").exists()):
            continue
        rows = builder(midx)
        total += len(rows)
        if a.verify:
            old = ([json.loads(l) for l in out.read_text(encoding="utf-8").splitlines() if l.strip()]
                   if out.exists() else [])
            previous = _license_pairs(old)
            expected = _license_pairs(rows)
            old_ids, new_ids = previous.keys(), expected.keys()
            if len(old) != len(rows) or previous != expected:
                changed = sorted(k for k in old_ids & new_ids if previous[k] != expected[k])[:3]
                problems += 1
                missing = sorted(new_ids - old_ids)[:3]
                extra = sorted(old_ids - new_ids)[:3]
                log.info(f"[{group}] 不一致：磁盘 {len(old)} 条 / 应 {len(rows)} 条"
                      f" | 缺 {missing} | 多 {extra} | 许可或特批状态变化 {changed}")
            else:
                log.info(f"[{group}] OK {len(rows)} 条")
            continue
        out.write_text(
            "\n".join(json.dumps(r, ensure_ascii=False) for r in rows) + "\n",
            encoding="utf-8",
        )
        log.info(f"[{group}] {len(rows)} 条 → {out.relative_to(CORPUS)}")
    if a.verify:
        log.info(f"[verify] 层 manifest 应生成 {total} 条；不一致组 {problems}")
        sys.exit(1 if problems else 0)
    log.info(f"[done] 层 manifest 共 {total} 条（l5/l6 已有 literature_manifest；6 预留学科空）")


if __name__ == "__main__":
    setup_logging()
    sys.exit(main())
