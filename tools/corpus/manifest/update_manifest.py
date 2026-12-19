#!/usr/bin/env python3
"""update_manifest.py — 语料清单更新器（MANIFEST.json）

计算新增语料的 sha256 与字节数，合并进 docs/MANIFEST.json。
用法：python -m tools.corpus.manifest.update_manifest [--force]
新增语料在 tools/corpus/manifest/registry_data.py 的 NEW_ENTRIES 中声明（path 相对 corpus/）。
元组：(path, layer, source_type, subject, title, license, license_type, note, year)

source_type 枚举（与 layer 正交，chunk payload 必填）：
  textbook / clinical_reference / guideline / review / frontier / terminology / drug_label
  NEW_ENTRIES 内仍可用旧中文标签书写，写入 MANIFEST 前统一归一为英文枚举。
"""
import argparse
import hashlib
import json
import sys
from datetime import datetime, timezone, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT))

from tools.corpus import config as _cfg  # noqa: E402
from tools.corpus.field_contract import (  # noqa: E402
    license_status_default,
    reference_role_for_layer,
)
from tools.corpus.metadata import (  # noqa: E402
    group_from_path,
    layer_from_path,
    normalize_layer,
    normalize_subject,
)
from tools.corpus.source_types import normalize_source_type  # noqa: E402
from tools.corpus.manifest.registry_data import (  # noqa: E402,F401
    NEW_ENTRIES,
    ROLE_OVERRIDES,
    extract_literature_title,
    extract_literature_year,
)
from tools.corpus.manifest.build_lifecycle_index import publish_text  # noqa: E402
from tools.corpus.manifest.prepare_textbook import registrations  # noqa: E402
from tools.corpus.log import get_logger, setup_logging  # noqa: E402

log = get_logger(__name__)

CORPUS = _cfg.corpus_root()
MANIFEST = _cfg.manifest_path()


def role_for_path(path: str) -> str:
    """reference_role：逐书覆盖优先，其余按层派生（L6 ⇒ supplementary，0002 v1.5）。

    层→角色表唯一事实源在 `rag_config.payload.reference_role_by_layer`（经
    `field_contract.reference_role_for_layer` 消费），本函数不复制第二套映射。
    推不出层的路径（非 `l{1..6}_*` 组）回落 primary，保持既有行为。
    """
    if path in ROLE_OVERRIDES:
        return ROLE_OVERRIDES[path]
    layer = layer_from_path(path)
    if not layer:
        return "primary"
    try:
        return reference_role_for_layer(layer)
    except KeyError:
        return "primary"


def sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def human(n: int) -> str:
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if n < 1024:
            return f"{n:.1f} {unit}"
        n /= 1024
    return f"{n:.1f} PB"


def apply_maintained_at(existing: dict | None, entry: dict, now: str) -> str:
    """F8：last_maintained_at 智能刷新（供巡检周期提醒消费）。

    - 新条目 → now；
    - 内容（sha256/size）变化 → now；
    - 未变 → 保留旧值；
    - 旧值缺失 → 回填 now。
    """
    if existing is None:
        return now
    changed = (existing.get("sha256") != entry.get("sha256")
               or existing.get("size_bytes") != entry.get("size_bytes"))
    if changed:
        return now
    return existing.get("last_maintained_at") or now


def main() -> None:
    ap = argparse.ArgumentParser(description="更新 docs/MANIFEST.json")
    ap.add_argument("--force", action="store_true", help="强制重新计算所有 sha256")
    a = ap.parse_args()

    # 首次建库没有旧清单。已有文件解析失败时继续报错，避免覆盖旧账。
    manifest = (json.loads(MANIFEST.read_text(encoding="utf-8"))
                if MANIFEST.exists() else {"entries": []})
    now = datetime.now(timezone(timedelta(hours=8))).isoformat()

    # 1) 清理：移除 path 已不存在的条目（语料被重新抓取/删除）
    before = len(manifest["entries"])
    manifest["entries"] = [e for e in manifest["entries"] if (CORPUS / e["path"]).exists()]
    removed = before - len(manifest["entries"])
    if before and removed == before:
        raise SystemExit("原清单中所有文件均不可见，检查挂载和工程根目录，未写总清单")
    if removed:
        log.info(f"[clean] 移除 {removed} 条失效条目（文件已不存在）")

    # 2) 等长更正也会影响 A3 的原件来源判断。Markdown 和纯文本每次重算，
    #    元数据字段（layer/source_type/subject/title/license/note）总是刷新。
    by_path = {e["path"]: e for e in manifest["entries"]}
    added = updated = 0
    local_roles = {}
    entries = list(NEW_ENTRIES)
    reserved = {e[0] for e in entries}
    try:
        receipts = {}
        for item, role, cid, fingerprint in registrations(CORPUS):
            receipts[cid] = fingerprint
            path = item[0]
            if path in reserved or path in local_roles:
                raise ValueError(f"重复登记: {path}")
            local_roles[path] = role
            entries.append(item)
    except (OSError, ValueError, KeyError, TypeError) as exc:
        raise SystemExit(f"本地教材登记无效，未更新总清单: {exc}") from exc
    previous = manifest.get("textbook_registrations", {})
    if not isinstance(previous, dict) or any(receipts.get(k) != v for k, v in previous.items()):
        raise SystemExit("教材登记缺失或版本变化，请先核对备份，未更新总清单")
    if receipts:
        manifest["textbook_registrations"] = receipts
    for path, layer, source_type, subject, title, license_, lt, note, year in entries:
        p = CORPUS / path
        if not p.exists():
            log.warning(f"[skip] 不存在: {path}")
            continue
        sz = p.stat().st_size
        existing = by_path.get(path)

        refresh = a.force or p.suffix.lower() in {".md", ".txt"}
        if existing and existing.get("size_bytes") == sz and not refresh:
            digest = existing["sha256"]  # 复用，避免重算大文件
        else:
            log.info(f"[hash] {path} ({human(sz)}) ...")
            digest = sha256(p)

        entry = {
            "path": path,
            "size_bytes": sz,
            "size_human": human(sz),
            "sha256": digest,
            "layer": normalize_layer(layer),      # 旧中文输入 → L1-L6
            "source_type": normalize_source_type(source_type),  # 旧中文输入 → 英文枚举
            "subject": normalize_subject(subject, layer, group_from_path(path), source_type),
            "title": title,
            "license": license_,
            "license_status": license_status_default(license_),  # 治理决策（真实执照→known；unknown/All Rights Reserved→demo）
            "license_type": lt,
            "note": note,
            "year": year,   # F12：可靠填真值，不确定记 unknown（禁止编造）
            "reference_role": role_for_path(path),
        }
        if existing is None:
            added += 1
        elif existing != entry:
            updated += 1
        # F8：末次维护时间戳——变更刷新/未变保留/缺失回填/新条目 now
        entry["last_maintained_at"] = apply_maintained_at(existing, entry, now)
        by_path[path] = entry

    # 3) 历史条目补 source_type / layer / subject / reference_role / license_status
    for e in by_path.values():
        e.setdefault("source_type", "textbook")
        e.setdefault("last_maintained_at", now)  # 存量回填
        e.setdefault("reference_role", "primary")  # 存量默认 primary
        e.setdefault("license_status", license_status_default(e.get("license", "")))  # 存量回填（2026-10-23）
        e["reference_role"] = local_roles.get(e["path"]) or role_for_path(e["path"])
        e["layer"] = normalize_layer(e.get("layer", ""))
        e["subject"] = normalize_subject(
            e.get("subject", ""), e.get("layer", ""), group_from_path(e["path"]))

    # 不静默丢弃已有条目。关闭特批后，应在发布副本中先处理这些资料。
    if not _cfg.demo_enabled():
        restricted = sum(e["license_status"] == "demo" for e in by_path.values())
        if restricted:
            raise SystemExit(f"license.demo_enabled 已关闭，仍有 {restricted} 条开发特批，未写总清单")

    manifest["entries"] = list(by_path.values())
    manifest["total_files"] = len(manifest["entries"])
    manifest["total_bytes"] = sum(e["size_bytes"] for e in manifest["entries"])
    manifest["corpus_root"] = str(CORPUS)
    manifest["generated_at"] = datetime.now(timezone(timedelta(hours=8))).isoformat()
    MANIFEST.parent.mkdir(parents=True, exist_ok=True)
    publish_text(MANIFEST, json.dumps(manifest, ensure_ascii=False, indent=2) + "\n")
    log.info(f"[done] 新增 {added} 条，更新 {updated} 条，总计 {manifest['total_files']} 条，"
          f"总 {human(manifest['total_bytes'])}")


if __name__ == "__main__":
    setup_logging()
    sys.exit(main())
