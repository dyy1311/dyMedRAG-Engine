#!/usr/bin/env python3
"""ingest_inbox.py — F1 人为添加管线（唯一入库入口，维护文档第 2.3 节标准）

扫描 corpus/_inbox/{l1..l6}/：
  - 伴生 `{stem}.meta.json` 缺失 → 拒收；
  - 三要素 license/source_url/year 缺一拒收，受限许可须显式特批；
  - `group` 学科/疾病标签（人为填写）：
      · L1-L4 组（如 l1_nutrition）→ 分发 raw/{group}/；
      · L5/L6 文献谱（如 l5_literature/varicocele）→ 分发 quality/{layer}/{谱}/
        （停泊质检态，等待六级命中打标与质检，收录裁决不豁免）；
      · 缺失或非法（含非法谱名）→ 不拒收，列入"待人工分类"警告清单，文件留原地；
  - 通过者首次探查即 register_raw 登记 lifecycle raw 态（幂等）；
  - 默认预览（零副作用）/ --apply（执行移动；拒收与未分类文件永不移动）。

跳过 `_` 前缀文件与 README.md（模板与指南常驻 inbox）。
"""
from __future__ import annotations

import argparse
import hashlib
import json
import sys
from collections import Counter
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT))

from tools.corpus import config as _cfg  # noqa: E402
from tools.corpus.field_contract import (  # noqa: E402
    RESTRICTED_LICENSE_VALUES,
    enum_values,
    license_status_default,
    license_values,
    norm_id,
    reference_role_for_layer,
    reference_role_issues,
)
from tools.corpus.label.disease_matching import DISEASE_ORDER  # noqa: E402
from tools.corpus.manifest.build_lifecycle_index import (  # noqa: E402
    GROUP_PREFIX,
    lifecycle_by_id,
    publish_text,
    register_raw,
)
from tools.corpus.metadata import normalize_layer, normalize_subject  # noqa: E402
from tools.corpus.source_types import is_valid_source_type, normalize_source_type  # noqa: E402
from tools.corpus.log import get_logger, setup_logging  # noqa: E402
log = get_logger(__name__)


# 枚举唯一事实源在 rag_config.enums.reference_role（本常量仅为兼容旧引用）
REFERENCE_ROLES = enum_values("reference_role")

LAYERS = ("l1", "l2", "l3", "l4", "l5", "l6")


def check_meta(meta: dict[str, Any]) -> tuple[bool, list[str]]:
    """三要素校验 + 受限执照特批（2026-10-23 双字段模型）：

    - license/source_url/year 缺一拒收；
    - license ∈ {unknown, All Rights Reserved}（受限执照事实）必须显式特批
      license_status="demo"，否则拒收（对齐「license 缺失不得入库」红线）；
    - 真实执照免特批（license_status 可省略，由派生补 known）；
    - group 缺失不拒收（由分发环节列入'待人工分类'警告清单）。
    """
    problems = [k for k in ("license", "source_url", "year")
                if not (isinstance(meta.get(k), str) and meta[k].strip()
                        or k == "year" and type(meta.get(k)) is int)]
    if problems:
        return False, problems
    lic = str(meta.get("license", "")).strip()
    status = str(meta.get("license_status", "")).strip()
    if lic in RESTRICTED_LICENSE_VALUES:
        if status != "demo":
            problems.append(f"license={lic!r} 受限执照未特批（需 license_status=demo）")
        elif not _cfg.demo_enabled():
            problems.append("license.demo_enabled 已关闭，不能接收开发特批语料")
    elif lic == "demo":
        problems.append("demo 应填在 license_status，license 须填写许可事实")
    elif lic not in license_values():
        problems.append(f"license 非法枚举: {lic}")
    elif status and status != license_status_default(lic):
        problems.append("license_status 与许可不符")
    return (not problems, problems)


def _dest_for(group: str) -> str | None:
    """group → 分发目标目录（相对 corpus）；非法返回 None。

    L1-L4 → raw/{group}/；L5/L6 → quality/{layer}/{谱}/（质检态停泊位）。
    """
    parts = group.split("/")
    if len(parts) > 2 or not all(parts):
        return None
    key = parts[0]
    if key not in GROUP_PREFIX:
        return None
    if key.startswith(("l5_", "l6_")):
        spectrum = parts[1] if len(parts) > 1 else ""
        if spectrum and spectrum not in DISEASE_ORDER:
            return None  # 非法疾病谱
        sub = spectrum or "unsorted"
        return f"quality/{key}/{sub}"
    if len(parts) > 1:
        return None  # L1-L4 group 不带二级谱
    return f"raw/{key}"


def _inbox_ids(cid: str, filename: str, layer: str) -> set[str]:
    """L1 首记按文件主体，分层后按完整文件名。两者共用一个篇号空间。"""
    ids = {cid}
    if layer == "L1":
        ids.add(f"L1-TEX-{norm_id(filename)}")
    return ids


def _unsafe_directory(root: Path, directory: Path) -> bool:
    """只接收本库内的真实目录。即使链接指向本库，清理时也可能误删另一层的文件。"""
    if not directory.is_relative_to(root) or ".." in directory.parts:
        return True
    current = root
    for name in directory.relative_to(root).parts:
        current /= name
        if current.is_symlink() or (current.exists() and not current.is_dir()):
            return True
    return False


def process_inbox(corpus_root: Path, apply: bool = False) -> dict[str, Any]:
    """扫描 inbox 并产出报告；apply=True 执行分发移动与 raw 登记。"""
    inbox_dir = _cfg.load()["structure"]["inbox_dir"]
    report: dict[str, Any] = {"accepted": [], "rejected": [], "unclassified": [], "moved": 0}
    candidates = []
    for layer in LAYERS:
        d = corpus_root / inbox_dir / layer
        if _unsafe_directory(corpus_root, d):
            report["rejected"].append({"file": f"{inbox_dir}/{layer}", "reason": "收件路径不是库内普通目录"})
            continue
        if not d.exists():
            continue
        files = sorted(f for f in d.iterdir() if not f.name.startswith("_") and f.name != "README.md"
                       and (f.is_symlink() or f.is_file()))
        bodies = [f for f in files if not f.name.endswith(".meta.json")]
        paired = {f.with_suffix(".meta.json") for f in bodies}
        for f in files:
            if f.name.endswith(".meta.json") and f not in paired:
                report["rejected"].append({"file": f"{inbox_dir}/{layer}/{f.name}",
                                           "reason": "孤立伴生文件，请核对目标正文和登记记录"})
        for f in bodies:
            meta_path = d / f"{f.stem}.meta.json"
            if f.is_symlink() or meta_path.is_symlink() or not norm_id(f.stem):
                report["rejected"].append({
                    "file": f"{inbox_dir}/{layer}/{f.name}",
                    "reason": "请使用普通文件，文件名主体至少含一个英文字母或数字"})
                continue
            if not meta_path.is_file():
                report["rejected"].append(
                    {"file": f"{inbox_dir}/{layer}/{f.name}", "reason": "缺伴生 .meta.json"})
                continue
            try:
                meta = json.loads(meta_path.read_text(encoding="utf-8"))
            except (json.JSONDecodeError, UnicodeDecodeError):
                meta = None
            if not isinstance(meta, dict):
                report["rejected"].append(
                    {"file": f"{inbox_dir}/{layer}/{f.name}", "reason": "meta.json 解析失败"})
                continue
            raw_st = str(meta.get("source_type", "")).strip()
            if raw_st and not is_valid_source_type(raw_st):
                report["rejected"].append({
                    "file": f"{inbox_dir}/{layer}/{f.name}",
                    "reason": f"source_type 非法枚举: {raw_st}"})
                continue
            if raw_st:  # 归一（中文旧值已在上面按非法枚举拒收，这里只做小写/去空白）
                meta["source_type"] = normalize_source_type(raw_st)
            role = str(meta.get("reference_role", "")).strip() or \
                reference_role_for_layer(normalize_layer(layer))
            if role not in REFERENCE_ROLES:
                report["rejected"].append({
                    "file": f"{inbox_dir}/{layer}/{f.name}",
                    "reason": f"reference_role 非法枚举: {role}"})
                continue
            role_bad = reference_role_issues(
                {"layer": normalize_layer(layer), "reference_role": role})
            if role_bad:  # 锁定层（L6/L3）不允许逐条覆盖
                report["rejected"].append({
                    "file": f"{inbox_dir}/{layer}/{f.name}",
                    "reason": role_bad[0]})
                continue
            ok, missing = check_meta(meta)
            if not ok:
                report["rejected"].append({
                    "file": f"{inbox_dir}/{layer}/{f.name}",
                    "reason": f"元数据不合格: {', '.join(missing)}"})
                continue
            meta["license"] = meta["license"].strip()
            group = str(meta.get("group", "")).strip()
            dest = _dest_for(group) if group.startswith(layer + "_") else None
            if not dest:
                reason = "缺 group 学科/疾病标签" if not group else f"非法 group: {group}"
                report["unclassified"].append(
                    {"file": f"{inbox_dir}/{layer}/{f.name}", "reason": reason})
                continue
            cid = f"{GROUP_PREFIX[group.split('/')[0]]}-{norm_id(f.stem)}"
            # 字段前移：归一后的固化字段随 meta 一起落盘（新语料入库即合规）
            layer_key = normalize_layer(f"L{group[1]}")
            subject_hint = group.split("/", 1)[1] if "/" in group else str(meta.get("subject", ""))
            subject_key = normalize_subject(subject_hint, layer_key, group,
                                            str(meta.get("source_type", "")))
            year_text = str(meta.get("year", "")).strip()
            meta.update({
                "layer": layer_key,
                "subject": subject_key,
                "source_type": str(meta.get("source_type", "")),
                "reference_role": role,
                "license_status": str(meta.get("license_status", "")).strip()
                    or license_status_default(str(meta.get("license", ""))),
                "year_status": "known" if (year_text.isdigit() and len(year_text) == 4) else "unknown",
            })

            candidates.append((cid, f, dest, meta, _inbox_ids(cid, f.name, layer_key)))

    # 先看完整批次，避免同篇号的第一份先移动，第二份才报错。
    counts = Counter(key for *_, ids in candidates for key in ids)
    existing = lifecycle_by_id(corpus_root)
    # 已分发但尚未生成分层清单时，也为原件保留最终篇号。
    reserved = set()
    for key, row in existing.items():
        state = (row.get("states") or {}).get("raw") or {}
        if state.get("tool") == "ingest_inbox" and state.get("path"):
            reserved.update(_inbox_ids(key, Path(state["path"]).name, row.get("layer")) - {key})
    for cid, f, dest, meta, ids in candidates:
        file = f.relative_to(corpus_root).as_posix()
        meta_path = f.with_suffix(".meta.json")
        target = corpus_root / dest / f.name
        sidecar = target.with_suffix(".meta.json")
        if _unsafe_directory(corpus_root, target.parent):
            report["rejected"].append({"file": file, "reason": "分发路径不是库内普通目录"})
            continue
        # 只有尚未清理的同一原件可以续跑。重投同名文件不能覆盖原库。
        body_ready = target.is_file() and not target.is_symlink() and target.samefile(f)
        metadata = json.dumps(meta, ensure_ascii=False, indent=2) + "\n"
        metadata_ready = (body_ready and sidecar.is_file() and not sidecar.is_symlink()
                          and sidecar.read_bytes() == metadata.encode("utf-8"))
        raw = (existing.get(cid, {}).get("states") or {}).get("raw") or {}
        registered = (metadata_ready and raw.get("tool") == "ingest_inbox"
                      and raw.get("path") == f"{dest}/{f.name}")
        if registered:
            with target.open("rb") as handle:
                digest = hashlib.file_digest(handle, "sha256").hexdigest()
            if not raw.get("sha256") or raw["sha256"] != digest:
                report["rejected"].append({"file": file, "reason": "原件指纹缺失或与收件登记不符，保留原件"})
                continue
        if (any(counts[key] > 1 for key in ids) or cid in reserved
                or any(key in existing for key in ids - {cid}) or (cid in existing and not registered)
                or (target.exists() and not body_ready) or target.is_symlink()
                or (sidecar.exists() and not metadata_ready) or sidecar.is_symlink()):
            report["rejected"].append({"file": file, "reason": f"篇号或目标文件冲突: {cid}"})
            continue
        report["accepted"].append({
            "file": file, "corpus_id": cid, "dest": dest, "license": meta["license"],
            "license_status": meta["license_status"],
        })
        if not apply:
            continue
        target.parent.mkdir(parents=True, exist_ok=True)
        if not body_ready:
            target.hardlink_to(f)
        if not metadata_ready:
            publish_text(sidecar, metadata)
        if not registered:
            register_raw(
                corpus_root, cid, f"{dest}/{f.name}", meta["license"],
                str(meta.get("title", f.stem)), str(meta["source_url"]), str(meta["year"]),
                layer=meta["layer"], source_type=meta["source_type"],
                reference_role=meta["reference_role"], subject=meta["subject"],
            )
        f.unlink()
        meta_path.unlink()
        report["moved"] += 1
    return report


def main() -> None:
    ap = argparse.ArgumentParser(description="F1 人为添加 inbox 管线")
    ap.add_argument("--apply", action="store_true", help="执行分发（默认 dry-run）")
    ap.add_argument("--corpus", default=str(_cfg.corpus_root()))
    ap.add_argument("--json", action="store_true", help="仅输出逐篇 JSON 报告，部分拒收时仍须核对各列表")
    a = ap.parse_args()
    if not a.json:
        setup_logging()
    report = process_inbox(Path(a.corpus), apply=a.apply)
    if a.json:
        print(json.dumps(report, ensure_ascii=False))
        return
    mode = "APPLY" if a.apply else "DRY-RUN"
    log.info(f"[F1] {mode}: 通过 {len(report['accepted'])}，拒收 {len(report['rejected'])}，"
          f"待人工分类 {len(report['unclassified'])}，已移动 {report['moved']}")
    for x in report["accepted"]:
        log.info(f"  [通过] {x['file']} → {x['dest']}  {x['corpus_id']}")
        if x["license_status"] == "demo":
            log.warning(f"  [开发特批] {x['corpus_id']} license={x['license']} license_status=demo")
    for x in report["rejected"]:
        log.warning(f"  [拒收] {x['file']}: {x['reason']}")
    for x in report["unclassified"]:
        log.info(f"  [待分类] {x['file']}: {x['reason']}")
    if not a.apply:
        log.info("[hint] 确认后加 --apply 执行分发")


if __name__ == "__main__":
    sys.exit(main())
