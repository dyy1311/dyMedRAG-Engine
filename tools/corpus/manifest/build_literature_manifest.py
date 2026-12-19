#!/usr/bin/env python3
"""build_literature_manifest.py — 文献层 manifest 维护 + 存量回溯打标（spec 0004）

疾病归类唯一规则源为 tools/disease_matching（六级命中 + primary_label 主标签）。

模式：
  --relabel                 存量回溯打标（L5+L6）：本地计算六级命中与主标签；
                            默认 dry-run 只出报告，加 --apply 执行。
  --relabel --apply         执行：删除弱匹配（T0/仅 T6，低于收录门槛）与重复副本；
                            将代表文件迁移至主疾病目录并重写头部
                            （# Disease → 主标签，补 # Hit，加 # Origin 溯源行）；
                            重写两个 manifest。
  --layer l5|l6 --verify    manifest ↔ 磁盘一致性校验（退出码 0/1）。
  --layer l5|l6             常规重建 manifest（抓取后调用；不迁移文件）。

报告：corpus/literature/_relabel_report.json（tier 分布 / 删除与迁移清单 / 留存 vs 配额）。
"""
from __future__ import annotations

import argparse
import hashlib
import json
import re
import sys
from collections import Counter, defaultdict
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT))

from tools.corpus import config as _cfg  # noqa: E402
from tools.corpus.field_contract import (  # noqa: E402
    license_status_default,
    reference_role_for_layer,
)
from tools.corpus.label.disease_matching import (  # noqa: E402
    DISEASE_QUOTA,
    MIN_INCLUSION_TIER,
    primary_label,
)
from tools.corpus.log import get_logger, setup_logging  # noqa: E402

log = get_logger(__name__)

CORPUS = _cfg.corpus_root()
LAYERS = {
    "l5": (_cfg.rel("l5_literature"), "literature_manifest.jsonl", "L5"),
    "l6": (_cfg.rel("l6_literature"), "literature_l6_manifest.jsonl", "L6"),
}
# corpus_id 前缀（附录 B.2 自然键前缀化；层 manifest 主键统一 corpus_id）
ID_PREFIX = {"l5": "L5-LIT", "l6": "L6-LIT"}
REPORT_PATH = CORPUS / LAYERS["l5"][0] / "_relabel_report.json"
# L6 的 updated_at 取 A1 的登记事实（last_maintained_at 日期），绝不用文件 mtime 冒充
UPDATED_AT_LAYERS = {"L6"}


# ---------- 元数据派生（A6/A7 产出端一次写全） ----------

def _year_status(year: object) -> str:
    if isinstance(year, int) and not isinstance(year, bool):
        return "known"
    if isinstance(year, str) and year.isdigit() and len(year) == 4:
        return "known"
    return "unknown"


def load_a1_index(manifest_path: Path | None = None) -> dict[str, dict]:
    """A1（docs/MANIFEST.json）按 path 索引；缺失或不可读时返回空索引（不猜）。"""
    p = Path(manifest_path or _cfg.manifest_path())
    try:
        raw = json.loads(p.read_text(encoding="utf-8"))
    except (FileNotFoundError, json.JSONDecodeError):
        log.warning(f"[a1] 无法读取 {p}，license/updated_at 将按「不编造」策略留空")
        return {}
    entries = raw.get("entries", raw) if isinstance(raw, dict) else raw
    return {e["path"]: e for e in entries
            if isinstance(e, dict) and e.get("path")}


def literature_meta(layer_key: str, *, path: str, year: object,
                    a1: dict[str, dict]) -> dict:
    """文献行的继承字段：source_type/license/license_status/year_status/reference_role(+updated_at)。

    - license 查 A1 同 path；查不到填 `unknown`（并派生 `demo` 特批），不编造；
    - `reference_role` 按层派生（L6 ⇒ supplementary，0002 v1.5），是 corpus 侧写入的继承字段；
    - `updated_at` 仅 L6，取 A1 `last_maintained_at` 的日期部分；A1 缺该字段则不写
      （由 `verify` / 审核 I-22 报出，绝不用文件 mtime 冒充）。
    """
    layer_tag = "L5" if layer_key == "l5" else "L6"
    entry = a1.get(path) or {}
    lic = str(entry.get("license") or "unknown")
    meta = {
        "source_type": "review" if layer_tag == "L5" else "frontier",
        "license": lic,
        "license_status": entry.get("license_status") or license_status_default(lic),
        "year_status": _year_status(year),
        "reference_role": reference_role_for_layer(layer_tag),
    }
    if layer_tag in UPDATED_AT_LAYERS:
        stamp = str(entry.get("last_maintained_at") or "").strip()
        if stamp:
            meta["updated_at"] = stamp[:10]
    return meta


# ---------- 头部解析与正文切分 ----------

# 头部键值行的键名白名单（新增头部键只改这里）。判据用「键名精确匹配」而非
# 「含冒号」——`# Hypertension: a review` 这类带冒号的真实标题不能被误判成元数据行。
META_KEYS = frozenset({
    "layer", "source", "origin", "type", "journal", "doi", "pmid", "pmcid",
    "license", "citations", "citation", "keywords", "received", "accepted",
    "published", "author", "authors", "disease", "year", "hit",
})


def _is_meta_line(body: str) -> bool:
    """头部键值行判定：`Type:`/`Layer:`/`Source:` 等已登记键都不是标题。

    2026-10-28 修复：此前只枚举 Layer/Disease/Year/Hit/Source/Origin，
    `# Type: Review` 被当成标题，`rebuild` 会把全部文献标题改写成 `Type: Review`。
    """
    key, sep, _ = body.partition(":")
    return bool(sep) and key.strip().lower() in META_KEYS


def parse_header(path: Path) -> dict:
    """解析文献 txt 头部：title/disease/pmcid/pmid/year/citations/hit_tier。"""
    info = {"pmcid": path.stem, "title": "", "disease": "", "pmid": "",
            "year": "", "citations": 0, "hit_tier": 0}
    for line in path.read_text(encoding="utf-8", errors="replace").splitlines()[:12]:
        s = line.strip()
        if not s.startswith("# "):
            continue
        body = s[2:].strip()
        if not _is_meta_line(body):
            info["title"] = info["title"] or body
            continue
        if body.startswith("Disease:"):
            parts = [p.strip() for p in body.split("|")]
            info["disease"] = parts[0][len("Disease:"):].strip()
            for p in parts[1:]:
                if p.startswith("PMCID:"):
                    info["pmcid"] = p[len("PMCID:"):].strip()
                elif p.startswith("PMID:"):
                    info["pmid"] = p[len("PMID:"):].strip()
        elif body.startswith("Year:"):
            parts = [p.strip() for p in body.split("|")]
            info["year"] = parts[0][len("Year:"):].strip()
            for p in parts[1:]:
                if p.startswith("Citations:"):
                    try:
                        info["citations"] = int(p[len("Citations:"):].strip())
                    except ValueError:
                        pass
        elif body.startswith("Hit:"):
            try:
                info["hit_tier"] = int(body[len("Hit:"):].strip().split()[0])
            except (ValueError, IndexError):
                pass
    return info


def _split_sections(text: str) -> tuple[str, str, str]:
    """切分 title / abstract / body（供 primary_label 判定）。"""
    lines = text.splitlines()
    title = ""
    abs_start = body_start = None
    for i, l in enumerate(lines):
        s = l.strip()
        if s.startswith("## 摘要"):
            abs_start = i + 1
            continue
        if s.startswith("## 正文"):
            body_start = i + 1
            break
        if s.startswith("# ") and not title:
            b = s[2:].strip()
            if not _is_meta_line(b):
                title = b
    abstract = "\n".join(lines[abs_start: body_start - 1]) if (abs_start and body_start) else ""
    body = "\n".join(lines[body_start:]) if body_start else ""
    return title, abstract, body


# ---------- 回溯打标（relabel） ----------

def _sha256_file(p: Path) -> str:
    """文件 sha256（字节级指纹）。"""
    h = hashlib.sha256()
    with p.open("rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def _move_with_header(src: Path, dst: Path, primary: str, origin: str,
                      tier: int) -> tuple[str, str]:
    """迁移文件并重写头部：Disease → 主标签，补 # Hit，加 # Origin 溯源行。

    返回 (sha256_before, sha256_after)——迁移前后双指纹，
    保证 relabel 头部重写导致的内容变更可追溯。
    """
    sha256_before = _sha256_file(src)
    lines = src.read_text(encoding="utf-8", errors="replace").splitlines()
    out: list[str] = []
    hit_seen = origin_seen = False
    for l in lines:
        s = l.strip()
        if s.startswith("# Disease:"):
            l = re.sub(r"(# Disease:)\s*\S+", rf"\g<1> {primary}", l, count=1)
        elif s.startswith("# Hit:"):
            hit_seen = True
        elif s.startswith("# Source:"):
            if not hit_seen:
                out.append(f"# Hit: {tier}")
                hit_seen = True
            if not origin_seen:
                l = f"{l}\n# Origin: {origin}（relabel 迁移）"
                origin_seen = True
        out.append(l)
    dst.parent.mkdir(parents=True, exist_ok=True)
    dst.write_text("\n".join(out) + "\n", encoding="utf-8")
    sha256_after = _sha256_file(dst)
    src.unlink()
    return sha256_before, sha256_after


def relabel_layer(corpus_root: Path, layer_key: str, apply: bool = False,
                  manifest_path: Path | None = None) -> tuple[dict, list]:
    """对单层（L5 或 L6）做回溯打标：分级 → 删除/迁移/manifest。

    按 pmcid 分组（同 pmcid 跨目录副本正文一致）：代表文件优先取
    目录==主标签者，其余副本删除；代表文件目录与主标签不符则迁移。
    """
    base_name, mf_name, layer_tag = LAYERS[layer_key]
    base = corpus_root / base_name
    a1 = load_a1_index(manifest_path)

    groups: dict[str, list[Path]] = defaultdict(list)
    for p in sorted(base.glob("*/PMC*.txt")):
        groups[p.stem].append(p)

    entries: list[dict] = []
    deleted: list[dict] = []
    moved: list[dict] = []
    tier_dist: Counter = Counter()
    kept_by_spectrum: Counter = Counter()

    for pmcid, paths in sorted(groups.items()):
        text = paths[0].read_text(encoding="utf-8", errors="replace")
        title, abstract, body = _split_sections(text)
        header = parse_header(paths[0])
        primary, tiers = primary_label(title, [], abstract, body)

        if not primary:  # T0 或仅 T6：低于收录门槛，整组删除
            deleted.extend(
                {"path": str(p), "reason": "below_threshold", "origin": p.parent.name}
                for p in paths
            )
            continue

        tier = tiers[primary]
        tier_dist[tier] += 1
        kept_by_spectrum[primary] += 1

        rep = next((p for p in paths if p.parent.name == primary), paths[0])
        for p in paths:
            if p != rep:
                deleted.append({"path": str(p), "reason": "duplicate",
                                "origin": p.parent.name})
        if rep.parent.name != primary:
            moved.append({
                "pmcid": pmcid,
                "src": str(rep),
                "dst": str(base / primary / rep.name),
                "origin": rep.parent.name, "to": primary, "tier": tier,
            })

        entries.append({
            "corpus_id": f"{ID_PREFIX[layer_key]}-{pmcid}",
            "pmcid": pmcid,
            "pmid": header["pmid"],
            "title": header["title"] or title,
            "year": header["year"],
            "citations": header["citations"],
            "primary_disease": primary,
            "diseases": sorted(tiers),
            "hit_tier": tier,
            "path": f"{base_name}/{primary}/{rep.name}",
            "layer": layer_tag,
            **literature_meta(layer_key, path=f"{base_name}/{primary}/{rep.name}",
                              year=header["year"], a1=a1),
        })

    if apply:
        for d in deleted:
            Path(d["path"]).unlink()
        for m in moved:
            m["sha256_before"], m["sha256_after"] = _move_with_header(
                Path(m["src"]), Path(m["dst"]),
                m["to"], m["origin"], m["tier"],
            )
        write_manifest(entries, base / mf_name)

    report = {
        "layer": layer_tag,
        "total_files": sum(len(v) for v in groups.values()),
        "unique_pmcid": len(groups),
        "kept": len(entries),
        "tier_distribution": {str(k): v for k, v in sorted(tier_dist.items())},
        "kept_by_spectrum": dict(sorted(kept_by_spectrum.items())),
        "quota": dict(DISEASE_QUOTA),
        "deleted": deleted,
        "moved": moved,
    }
    return report, entries


# ---------- 常规重建 / 校验 ----------

def write_manifest(rows: list[dict], out: Path) -> None:
    out.write_text(
        "\n".join(json.dumps(r, ensure_ascii=False) for r in rows) + "\n",
        encoding="utf-8",
    )


def rebuild(base_dir: Path, layer_key: str, *, manifest_path: Path | None = None,
            dry_run: bool = False) -> list[dict]:
    """常规重建 manifest（抓取后调用）：按 primary_label 判定，不迁移文件。

    `dry_run=True` 只出与磁盘现状的逐行 diff 摘要、不写文件（用于「不该变的层
    必须零 diff」的守护，如 L5）。
    """
    base_name, mf_name, layer_tag = LAYERS[layer_key]
    a1 = load_a1_index(manifest_path)
    groups: dict[str, list[Path]] = defaultdict(list)
    for p in sorted(base_dir.glob("*/PMC*.txt")):
        groups[p.stem].append(p)

    rows: list[dict] = []
    for pmcid, paths in sorted(groups.items()):
        text = paths[0].read_text(encoding="utf-8", errors="replace")
        title, abstract, body = _split_sections(text)
        header = parse_header(paths[0])
        primary, tiers = primary_label(title, [], abstract, body)
        if not primary:
            continue
        # 不迁移文件：path 必须是磁盘实路径。主标签只写 primary_disease。
        # 新谱加入后旧篇可能改判主标签，文件仍留在原谱目录。
        rep = next((p for p in paths if p.parent.name == primary), paths[0])
        rel = f"{base_name}/{rep.parent.name}/{rep.name}"
        rows.append({
            "corpus_id": f"{ID_PREFIX[layer_key]}-{pmcid}",
            "pmcid": pmcid,
            "pmid": header["pmid"],
            "title": header["title"] or title,
            "year": header["year"],
            "citations": header["citations"],
            "primary_disease": primary,
            "diseases": sorted(tiers),
            "hit_tier": tiers[primary],
            "path": rel,
            "layer": layer_tag,
            **literature_meta(layer_key, path=rel, year=header["year"], a1=a1),
        })
    out = base_dir / mf_name
    if dry_run:
        _report_diff(out, rows)
        return rows
    write_manifest(rows, out)
    return rows


def _report_diff(out: Path, rows: list[dict]) -> None:
    """dry-run：按 corpus_id 比对新旧行，只打印字段级差异摘要，不写文件。"""
    old = []
    if out.exists():
        old = [json.loads(l) for l in
               out.read_text(encoding="utf-8").splitlines() if l.strip()]
    old_by_id = {str(r.get("corpus_id")): r for r in old}
    new_by_id = {str(r.get("corpus_id")): r for r in rows}
    added = sorted(set(new_by_id) - set(old_by_id))
    removed = sorted(set(old_by_id) - set(new_by_id))
    changed = sorted(
        cid for cid in set(old_by_id) & set(new_by_id)
        if {k: v for k, v in old_by_id[cid].items()} != new_by_id[cid])
    log.info(f"[dry-run] {out.name}: 现有 {len(old)} 行 → 新 {len(rows)} 行；"
             f"新增 {len(added)} / 删除 {len(removed)} / 变更 {len(changed)}")
    for cid in changed[:10]:
        before, after = old_by_id[cid], new_by_id[cid]
        keys = sorted(k for k in set(before) | set(after) if before.get(k) != after.get(k))
        log.info(f"  ~ {cid}: " + "，".join(
            f"{k}: {before.get(k)!r} → {after.get(k)!r}" for k in keys))


def verify(corpus_root: Path, layer_key: str) -> list[str]:
    """manifest ↔ 磁盘一致性校验。"""
    base_name, mf_name, _ = LAYERS[layer_key]
    base = corpus_root / base_name
    mf = base / mf_name
    if not mf.exists():
        return [f"manifest 不存在: {mf}"]
    rows = [json.loads(l) for l in mf.read_text(encoding="utf-8").splitlines() if l.strip()]
    disk = {p.stem for p in base.glob("*/PMC*.txt")}
    issues: list[str] = []
    if len(rows) != len(disk):
        issues.append(f"manifest {len(rows)} 行 != 磁盘唯一 PMCID {len(disk)}")
    for r in rows:
        if not (corpus_root / r.get("path", "")).exists():
            issues.append(f"{r.get('pmcid')} path 不存在: {r.get('path')}")
        if r.get("primary_disease") not in r.get("diseases", []):
            issues.append(f"{r.get('pmcid')} primary_disease 不在 diseases")
        if not 1 <= int(r.get("hit_tier", 0)) <= MIN_INCLUSION_TIER:
            issues.append(f"{r.get('pmcid')} hit_tier 越界: {r.get('hit_tier')}")
        # R-31：corpus_id 非空（层 manifest 主键统一规范）
        if not str(r.get("corpus_id", "")).strip():
            issues.append(f"{r.get('pmcid')} corpus_id 缺失（层 manifest 主键规范）")
        # 0002 v1.5：角色按层（L6 ⇒ supplementary）；L6 updated_at 必填
        layer_tag = LAYERS[layer_key][2]
        want_role = reference_role_for_layer(layer_tag)
        if r.get("reference_role") != want_role:
            issues.append(
                f"{r.get('pmcid')} reference_role={r.get('reference_role')!r}，"
                f"{layer_tag} 应为 {want_role!r}")
        if layer_tag in UPDATED_AT_LAYERS and not str(r.get("updated_at") or "").strip():
            issues.append(f"{r.get('pmcid')} 缺 updated_at（L6 必填，取 A1 登记日）")
    seen_ids: dict[str, str] = {}
    for r in rows:
        cid = str(r.get("corpus_id", "")).strip()
        if cid and cid in seen_ids:
            issues.append(f"{cid} corpus_id 重复（与 {seen_ids[cid]}，每份层 manifest 内须唯一）")
        elif cid:
            seen_ids[cid] = r.get("pmcid", "?")
    missing = disk - {r.get("pmcid") for r in rows}
    if missing:
        issues.append(f"磁盘有但 manifest 缺: {sorted(missing)[:10]}")
    return issues


# ---------- CLI ----------

def main() -> None:
    ap = argparse.ArgumentParser(description="文献层 manifest 维护 + 存量回溯打标")
    ap.add_argument("--layer", choices=list(LAYERS), help="l5 或 l6（非 relabel 模式必填）")
    ap.add_argument("--relabel", action="store_true", help="存量回溯打标（L5+L6）")
    ap.add_argument("--apply", action="store_true", help="与 --relabel 连用：执行删除/迁移/重写 manifest")
    ap.add_argument("--verify", action="store_true", help="一致性校验（退出码 0/1）")
    ap.add_argument("--dry-run", action="store_true", help="重建模式：只出与现状的 diff 摘要，不写文件")
    ap.add_argument("--manifest", default=None, help="A1 总账本路径（默认 corpus_config.structure.manifest）")
    ap.add_argument("--corpus", default=str(CORPUS))
    a = ap.parse_args()

    corpus_root = Path(a.corpus)

    if a.relabel:
        full_report: dict = {"generated_at": datetime.now(timezone(timedelta(hours=8))).isoformat(),
                             "apply": a.apply, "threshold": f"T1-T{MIN_INCLUSION_TIER}"}
        for layer_key in ("l5", "l6"):
            report, _ = relabel_layer(corpus_root, layer_key, apply=a.apply,
                                      manifest_path=Path(a.manifest) if a.manifest else None)
            full_report[layer_key] = report
            r = report
            log.info(f"[{r['layer']}] 文件 {r['total_files']} / 唯一 {r['unique_pmcid']} / "
                  f"留存 {r['kept']}；删除 {len(r['deleted'])}（弱匹配+重复），"
                  f"迁移 {len(r['moved'])}")
            log.info(f"  tier 分布 {r['tier_distribution']}")
            log.info(f"  各谱留存 {r['kept_by_spectrum']}（配额 {r['quota']['hypertension']}/{r['quota']['stroke']}）")
        REPORT_PATH.write_text(json.dumps(full_report, ensure_ascii=False, indent=1),
                               encoding="utf-8")
        mode = "APPLY 已执行" if a.apply else "DRY-RUN（加 --apply 执行）"
        log.info(f"[report] {REPORT_PATH}（{mode}）")
        if not a.apply:
            log.info("[hint] 确认报告后运行: python tools/corpus/manifest/build_literature_manifest.py --relabel --apply")
        else:
            log.info("[hint] 请重跑: python tools/corpus/manifest/update_manifest.py 刷新 MANIFEST.json")
        return

    if not a.layer:
        ap.error("--layer 为必填（或使用 --relabel）")

    if a.verify:
        issues = verify(corpus_root, a.layer)
        log.info(f"[verify] {a.layer}: 问题 {len(issues)}")
        for i in issues[:20]:
            log.error(f"  [X] {i}")
        sys.exit(0 if not issues else 1)

    rows = rebuild(corpus_root / LAYERS[a.layer][0], a.layer,
                   manifest_path=Path(a.manifest) if a.manifest else None,
                   dry_run=a.dry_run)
    mode = "DRY-RUN（未写文件）" if a.dry_run else "已写入"
    log.info(f"[rebuild] {a.layer}: manifest {len(rows)} 行（唯一 PMCID）；{mode}")


if __name__ == "__main__":
    setup_logging()
    sys.exit(main())
