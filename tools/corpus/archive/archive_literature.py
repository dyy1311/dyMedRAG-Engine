#!/usr/bin/env python3
"""archive_literature.py — 文献层迭代裁剪与软删除归档（spec 0004 第 5.5/5.6 节）

迭代规则（用户确认 2026-10-19）：
  1) 配额不变（20，hypertension/diabetes 30）为库内总量上限，宁缺毋滥；
  2) 六级命中不变，强相关优先（tier 升序）；
  3) 同级裁决序：权威期刊（IF 代理）> 发表时间（新优先）> RCT > 综述 > 普通研究
     > 引用数降序兜底（disease_matching.iterative_sort_key）；
  4) 出库文件软删除：移入归档目录 + 头部 `# Archived` 标签（不物理删除，可溯源），
     三方 manifest 同步——层 manifest（rebuild）/ 归档 manifest（累积）/
     总体 MANIFEST（重跑 update_manifest.py）。

用法：
  python tools/corpus/archive/archive_literature.py            # 两层 dry-run 报告
  python tools/corpus/archive/archive_literature.py --apply    # 执行裁剪归档
  python tools/corpus/archive/archive_literature.py --verify    # 活跃库 + 归档一致性校验（退出码 0/1）
"""
from __future__ import annotations

import argparse
import hashlib
import json
import sys
from collections import defaultdict
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT))

from tools.corpus.manifest.build_literature_manifest import LAYERS, rebuild, verify  # noqa: E402
from tools.corpus.field_contract import reference_role_for_layer  # noqa: E402
from tools.corpus.label.disease_matching import DISEASE_QUOTA, iterative_sort_key, load_disease_terms  # noqa: E402
from tools.corpus import config as _cfg  # noqa: E402
from tools.corpus.log import get_logger, setup_logging  # noqa: E402
log = get_logger(__name__)


CORPUS = _cfg.corpus_root()
ARCHIVE_DIRS = {"l5": _cfg.rel("l5_archive"), "l6": _cfg.rel("l6_archive")}


def _sha256_file(p: Path) -> str:
    """文件 sha256（字节级指纹）。"""
    h = hashlib.sha256()
    with p.open("rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def parse_info(path: Path) -> dict:
    """解析文献头部：pmcid/title/journal/year/citations/hit_tier/type。"""
    info = {"pmcid": path.stem, "title": "", "journal": "", "year": "",
            "citations": 0, "hit_tier": 0, "type": "Other"}
    for line in path.read_text(encoding="utf-8", errors="replace").splitlines()[:12]:
        s = line.strip()
        if not s.startswith("# "):
            continue
        body = s[2:].strip()
        if body.startswith("Year:"):
            parts = [p.strip() for p in body.split("|")]
            info["year"] = parts[0][len("Year:"):].strip()
            for p in parts[1:]:
                if p.startswith("Citations:"):
                    try:
                        info["citations"] = int(p[len("Citations:"):].strip())
                    except ValueError:
                        pass
                elif p.startswith("Journal:"):
                    info["journal"] = p[len("Journal:"):].strip()
        elif body.startswith("Hit:"):
            try:
                info["hit_tier"] = int(body[len("Hit:"):].strip().split()[0])
            except (ValueError, IndexError):
                pass
        elif body.startswith("Type:"):
            info["type"] = body[len("Type:"):].strip() or "Other"
        elif body.startswith(("Layer:", "Disease:", "Source:", "Origin:",
                              "Archived:")):
            continue
        else:
            info["title"] = body
    return info


def _archive_tag(origin_path: str, tier: int) -> str:
    today = datetime.now(timezone(timedelta(hours=8))).strftime("%Y-%m-%d")
    return (f"# Archived: {today} | reason: iteration_prune"
            f" | tier: {tier} | origin: {origin_path}")


def _archive_text(text: str, tag: str) -> str:
    """在头部 `# Source:` 行后插入软删除标签（正文原样保留）。"""
    lines = text.splitlines()
    out: list[str] = []
    inserted = False
    for l in lines:
        out.append(l)
        if not inserted and l.strip().startswith("# Source:"):
            out.append(tag)
            inserted = True
    if not inserted:
        out.append(tag)
    return "\n".join(out) + ("\n" if text.endswith("\n") else "")


def prune_layer(corpus_root: Path, layer_key: str, quota_map: dict | None = None,
                apply: bool = False) -> dict:
    """按迭代裁决序裁剪超配额文献；出库文件软删除归档。

    幂等：出库文件已移走后再次执行，to_archive 为空、不重复归档。
    """
    base_name = LAYERS[layer_key][0]
    base = corpus_root / base_name
    quota = quota_map if quota_map is not None else DISEASE_QUOTA
    archive_base = corpus_root / ARCHIVE_DIRS[layer_key]

    by_spectrum: dict[str, list[tuple[Path, dict]]] = defaultdict(list)
    for p in sorted(base.glob("*/PMC*.txt")):
        by_spectrum[p.parent.name].append((p, parse_info(p)))

    to_archive: list[dict] = []
    kept_by_spectrum: dict[str, int] = {}
    for spectrum, items in sorted(by_spectrum.items()):
        q = int(quota.get(spectrum, 20))
        # 迭代裁决序：tier ↑ > 期刊层级 ↑ > 年份新 > RCT<综述<普通 > 引用降序
        items.sort(key=lambda x: iterative_sort_key(
            x[1]["hit_tier"], x[1]["journal"], x[1]["year"],
            x[1]["type"], x[1]["citations"]))
        keep, out = items[:q], items[q:]
        kept_by_spectrum[spectrum] = len(keep)
        for p, info in out:
            to_archive.append({
                "spectrum": spectrum,
                "pmcid": info["pmcid"],
                "tier": info["hit_tier"],
                "src": str(p),
                "origin_path": f"{base_name}/{spectrum}/{p.name}",
                "archive_path": f"{ARCHIVE_DIRS[layer_key]}/{spectrum}/{p.name}",
            })

    archived = 0
    if apply and to_archive:
        am_path = archive_base / "archive_manifest.jsonl"
        existing: list[dict] = []
        if am_path.exists():
            existing = [json.loads(l) for l in
                        am_path.read_text(encoding="utf-8").splitlines() if l.strip()]
        # 在移走第一篇之前核对整层候选及重建层清单所需的词表。
        existing_ids = {r["pmcid"] for r in existing}
        for item in to_archive:
            dst = corpus_root / item["archive_path"]
            if item["pmcid"] in existing_ids or dst.exists() or dst.is_symlink():
                raise ValueError(f"归档冲突 {item['pmcid']}，请核对既有版本与归档清单")
            existing_ids.add(item["pmcid"])
        try:
            load_disease_terms()
        except (OSError, ValueError, KeyError, TypeError) as exc:
            raise ValueError(f"请先核对 MeSH 词表，该层未执行归档: {exc}") from exc
        now = datetime.now(timezone(timedelta(hours=8))).isoformat()
        for item in to_archive:
            src = Path(item["src"])
            dst = corpus_root / item["archive_path"]
            dst.parent.mkdir(parents=True, exist_ok=True)
            sha256_before = _sha256_file(src)  # 活跃态指纹（unlink 前锚定）
            text = src.read_text(encoding="utf-8", errors="replace")
            with dst.open("x", encoding="utf-8") as stream:
                stream.write(_archive_text(text, _archive_tag(item["origin_path"], item["tier"])))
            sha256_after = _sha256_file(dst)  # 加 # Archived 标签后指纹
            src.unlink()  # 软删除：移动保留，不物理删除内容
            existing.append({
                "corpus_id": f"{LAYERS[layer_key][2]}-LIT-{item['pmcid']}",
                "pmcid": item["pmcid"],
                "spectrum": item["spectrum"],
                "tier": item["tier"],
                "title": parse_info(dst)["title"],
                "reason": "iteration_prune",
                "archived_at": now,
                "origin_path": item["origin_path"],
                "archive_path": item["archive_path"],
                "sha256_before": sha256_before,
                "sha256_after": sha256_after,
                "layer": LAYERS[layer_key][2],
                # 继承字段由 corpus 侧写入（0002 v1.5）：L6 ⇒ supplementary
                "reference_role": reference_role_for_layer(LAYERS[layer_key][2]),
            })
            archived += 1
        am_path.write_text(
            "\n".join(json.dumps(r, ensure_ascii=False) for r in existing) + "\n",
            encoding="utf-8")
        # 三方同步之一：层 manifest 重建（仅配额内）
        rebuild(base, layer_key)

    return {"to_archive": to_archive, "kept_by_spectrum": kept_by_spectrum,
            "archived": archived}


def _verify_archives(corpus_root: Path) -> list[str]:
    """校验：活跃库一致性 + 归档记录 ↔ 归档文件 ↔ 头部标签。"""
    issues: list[str] = []
    for layer_key in ("l5", "l6"):
        issues += verify(corpus_root, layer_key)
        am = corpus_root / ARCHIVE_DIRS[layer_key] / "archive_manifest.jsonl"
        if not am.exists():
            continue
        rows = [json.loads(l) for l in
                am.read_text(encoding="utf-8").splitlines() if l.strip()]
        for r in rows:
            fp = corpus_root / r["archive_path"]
            if not fp.exists():
                issues.append(f"归档记录无对应文件: {r['archive_path']}")
                continue
            text = fp.read_text(encoding="utf-8", errors="replace")
            if "# Archived:" not in text:
                issues.append(f"{r['pmcid']} 归档文件缺 # Archived 标签")
    return issues


def main() -> None:
    ap = argparse.ArgumentParser(description="文献层迭代裁剪与软删除归档")
    ap.add_argument("--apply", action="store_true", help="执行归档（默认 dry-run 只报告）")
    ap.add_argument("--verify", action="store_true", help="活跃库 + 归档一致性校验")
    ap.add_argument("--corpus", default=str(CORPUS))
    a = ap.parse_args()

    corpus_root = Path(a.corpus)

    if a.verify:
        issues = _verify_archives(corpus_root)
        log.info(f"[verify] 问题 {len(issues)}")
        for i in issues[:20]:
            log.error(f"  [X] {i}")
        sys.exit(0 if not issues else 1)
        return

    total_out = 0
    for layer_key in ("l5", "l6"):
        try:
            report = prune_layer(corpus_root, layer_key, apply=a.apply)
        except (OSError, ValueError) as exc:
            log.error(f"[{layer_key}] {exc}")
            raise SystemExit(1) from exc
        mode = "APPLY" if a.apply else "DRY-RUN"
        log.info(f"[{layer_key}] {mode}: 出库 {len(report['to_archive'])} 篇，"
              f"各谱保留 {report['kept_by_spectrum']}")
        for item in report["to_archive"][:10]:
            log.info(f"    - {item['spectrum']}/{item['pmcid']} (tier {item['tier']})")
        if len(report["to_archive"]) > 10:
            log.info(f"    ... 共 {len(report['to_archive'])} 篇")
        total_out += len(report["to_archive"])

    if a.apply:
        log.info(f"[done] 已软删除归档 {total_out} 篇（三方 manifest 已同步层/归档两方）")
        log.info("[hint] 请重跑: python -m tools.corpus.manifest.update_manifest 刷新总体 MANIFEST.json")
    else:
        log.info(f"[dry-run] 出库合计 {total_out} 篇；确认后加 --apply 执行")


if __name__ == "__main__":
    setup_logging()
    sys.exit(main())
