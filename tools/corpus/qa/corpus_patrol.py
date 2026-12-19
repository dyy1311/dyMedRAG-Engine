#!/usr/bin/env python3
"""corpus_patrol.py — F7 自检巡检（维护动作前置，维护文档第 1 章）

五查（纯只读，报告外零写入）：
  ① inbox 待处理探查（跳过 `_` 前缀与 README）；
  ② 完整性：quick=存在+size 比对（不读内容）；full=追加 sha256 重算比对；
  ③ license 双字段校验（2026-10-23 双字段模型）：
     license_invalid（阻断）= 空值 / 非法组合（受限值 unknown·All Rights Reserved 未特批、
       demo 配正常执照）；关闭特批时阻断所有 demo；license_warnings（非阻断）= 开启时受限值 + demo 特批
       （警告督促查证/换源，不改退出码）；
  ④ 标签完整性（layer/source_type/license 任一空）；
  ⑤ 周期到期提醒（各层最旧 last_maintained_at 对照 update_cycle 天数阈值，
     提前 remind_ahead_days 提醒）。

输出 corpus/_patrol_report.json；退出码 0=健康 / 1=有需处理项（可接 cron）。
--completeness 预留（G4，语料库完全构建后启用，当前调用即提示未启用）。
"""
from __future__ import annotations

import argparse
import json
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT))

from tools.corpus import config as _cfg  # noqa: E402
from tools.corpus.field_contract import (  # noqa: E402
    RESTRICTED_LICENSE_VALUES,
    enum_values,
    reference_role_issues,
)
from tools.corpus.log import get_logger, setup_logging  # noqa: E402
log = get_logger(__name__)


MANIFEST = _cfg.manifest_path()

LAYERS = ("l1", "l2", "l3", "l4", "l5", "l6")

# L1 层 reference_role 合法值：契约枚举派生（排除 L3 专属 not_applicable），
# 枚举变更自动跟随，不再独立硬编码第二套。
REFERENCE_ROLES_L1 = tuple(
    r for r in enum_values("reference_role") if r != "not_applicable"
)

# MANIFEST layer 字段（英文 L1-L6）→ update_cycle 键
LAYER_CYCLE_KEY = {
    "L1": "l1", "L2": "l2", "L3": "l3",
    "L4": "l4", "L5": "l5", "L6": "l6",
}

_CYCLE_DAYS = {"daily": 1, "weekly": 7, "monthly": 30,
               "quarterly": 91, "yearly": 365}


def parse_cycle_days(spec: str) -> int:
    """周期统一解析为天数：daily/weekly/monthly/quarterly/yearly 或 '180d' 形式。"""
    s = str(spec).strip().lower()
    if s in _CYCLE_DAYS:
        return _CYCLE_DAYS[s]
    if s.endswith("d") and s[:-1].isdigit():
        return int(s[:-1])
    return 0


def tag_incomplete(entries: list[dict]) -> list[str]:
    """标签完整性：layer/source_type/license 非空；L1 查 role 枚举；
    L5/L6 按层角色（L6 恒 supplementary，0002 v1.5）。"""
    bad: list[str] = []
    for e in entries:
        if (not str(e.get("layer", "")).strip()
                or not str(e.get("source_type", "")).strip()
                or not str(e.get("license", "")).strip()):
            bad.append(e.get("path", "?"))
            continue
        layer_tag = str(e.get("layer", "")).strip().upper()
        if layer_tag.startswith("L1"):
            role = str(e.get("reference_role", "")).strip()
            if role not in REFERENCE_ROLES_L1:
                bad.append(e.get("path", "?"))
                continue
        if reference_role_issues({"layer": layer_tag,
                                  "reference_role": e.get("reference_role")}):
            bad.append(e.get("path", "?"))
    return bad


def _oldest_by_cycle(entries: list[dict]) -> dict[str, str | None]:
    """各 update_cycle 键下最旧 last_maintained_at。"""
    oldest: dict[str, str | None] = {}
    for e in entries:
        key = LAYER_CYCLE_KEY.get(e.get("layer", ""))
        if not key:
            continue
        ts = e.get("last_maintained_at")
        cur = oldest.get(key)
        if cur is None or (ts and ts < cur):
            oldest[key] = ts
    return oldest


def _sha256(p: Path) -> str:
    import hashlib
    h = hashlib.sha256()
    with p.open("rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def _read_entries(manifest: Path, root: Path) -> tuple[list[dict], str | None]:
    """先核对整份清单，避免把缺失、损坏的清单当成零项通过。"""
    try:
        data = json.loads(manifest.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return [], "missing"
    except (OSError, ValueError, RecursionError):
        return [], "unreadable"
    if not isinstance(data, dict) or not isinstance(data.get("entries"), list):
        return [], "invalid_entries"
    entries = data["entries"]
    if "total_files" in data and (type(data["total_files"]) is not int or data["total_files"] != len(entries)):
        return [], "count_mismatch"
    if not entries:
        return [], "empty"

    base = root.resolve()
    seen = set()
    for entry in entries:
        if not isinstance(entry, dict) or not isinstance(entry.get("path"), str):
            return [], "invalid_entry"
        name = entry["path"]
        path = base / name
        try:
            if (not name.strip() or ".." in Path(name).parts or Path(name).is_absolute()
                    or path == base or path.resolve() != path):
                return [], "invalid_path"
        except (OSError, ValueError, RuntimeError):
            return [], "invalid_path"
        if path in seen:
            return [], "duplicate_path"
        seen.add(path)
        if not isinstance(entry.get("layer", ""), str):
            return [], "invalid_entry"
        ts = entry.get("last_maintained_at")
        if ts:
            try:
                if datetime.fromisoformat(ts).tzinfo is None:
                    return [], "invalid_entry"
            except (TypeError, ValueError):
                return [], "invalid_entry"
    return entries, None


def run_patrol(manifest_path: Path, corpus_root: Path,
               cfg: dict | None = None, mode: str | None = None) -> tuple[dict, int]:
    """执行五查，返回 (report, exit_code)。测试可注入 mini cfg。"""
    c = cfg if cfg is not None else _cfg.load()
    patrol_cfg = c.get("patrol", {})
    mode = mode or patrol_cfg.get("hash_mode", "quick")
    remind_ahead = int(patrol_cfg.get("remind_ahead_days", 3))
    inbox_dir = c.get("structure", {}).get("inbox_dir", "_inbox")

    entries, manifest_error = _read_entries(manifest_path, corpus_root)

    # ① inbox 待处理
    inbox_pending = []
    revision = corpus_root / _cfg.TEXTBOOK_REVISION
    if revision.exists() or revision.is_symlink():
        inbox_pending.append(_cfg.TEXTBOOK_REVISION)
        log.warning("教材换版尚未完成，请核对副本并续跑 prepare_textbook --revision")
    for layer in LAYERS:
        d = corpus_root / inbox_dir / layer
        if not d.exists():
            continue
        for f in sorted(d.iterdir()):
            if f.is_file() and not f.name.startswith("_") and f.name != "README.md" \
                    and not f.name.endswith(".meta.json"):
                inbox_pending.append(f"{inbox_dir}/{layer}/{f.name}")

    # ② 完整性
    missing, size_mismatch, hash_mismatch = [], [], []
    for e in entries:
        p = corpus_root / e["path"]
        if not p.is_file():
            missing.append(e["path"])
            continue
        if p.stat().st_size != e.get("size_bytes"):
            size_mismatch.append(e["path"])
        elif mode == "full" and (not e.get("sha256") or _sha256(p) != e["sha256"]):
            hash_mismatch.append(e["path"])

    # ③ license 双字段校验（2026-10-23 双字段模型）：
    #    license_invalid（阻断）：空值；非法组合（受限值 unknown/All Rights Reserved 未特批、
    #      demo 配正常执照——不变量 I-b 双向）
    #    license_warnings（非阻断）：受限值 + demo 特批 → 警告督促查证/换源
    allow_demo = _cfg.demo_enabled(c)
    license_invalid: list[str] = []
    license_warnings: list[str] = []
    for e in entries:
        path = e.get("path", "?")
        lic = str(e.get("license", "")).strip()
        st = str(e.get("license_status", "")).strip()
        if not lic:
            license_invalid.append(path)          # I-a：空值硬红线
            continue
        if lic in RESTRICTED_LICENSE_VALUES:
            if st == "demo" and allow_demo:
                license_warnings.append(path)      # 特批放行，警告督促换源
            else:
                license_invalid.append(path)      # 受限未特批，或特批开关已关闭
        elif st == "demo":
            license_invalid.append(path)          # I-b 反向：特批配正常执照

    # ④ 标签完整性
    tag_incomplete_paths = tag_incomplete(entries)

    # ⑤ 周期到期提醒
    cycles_due = []
    now = datetime.now(timezone(timedelta(hours=8)))
    oldest = _oldest_by_cycle(entries)
    for key, ts in oldest.items():
        days = parse_cycle_days(c.get("update_cycle", {}).get(key, "0"))
        if days <= 0:
            continue
        if not ts:
            cycles_due.append(f"{key}: 无维护时间戳（未知新旧，建议巡检全量）")
            continue
        age = (now - datetime.fromisoformat(ts)).days
        if age >= days - remind_ahead:
            cycles_due.append(
                f"{key}: 最旧条目已 {age} 天未维护（周期 {days} 天，提前 {remind_ahead} 天提醒）")

    # ⑥ 粒度（告警不阻断：早发现章节级入库；阻断门在 audit_fields I-18）
    from tools.corpus.qa.granularity import detect as granularity_detect, load_layer_rows
    gran = granularity_detect(load_layer_rows(corpus_root / "ingest"))

    checks = {
        "manifest_error": manifest_error,
        "inbox_pending": inbox_pending,
        "integrity": {"missing": missing, "size_mismatch": size_mismatch,
                      "hash_mismatch": hash_mismatch},
        "license_invalid": license_invalid,
        "license_warnings": license_warnings,   # 特批警告：非阻断，不改退出码
        "tag_incomplete": tag_incomplete_paths,
        "cycles_due": cycles_due,
        "granularity": [v.as_dict() for v in gran],
    }
    problems = (int(manifest_error is not None) + len(inbox_pending) + len(missing) + len(size_mismatch)
                + len(hash_mismatch) + len(license_invalid)
                + len(tag_incomplete_paths) + len(cycles_due))
    report = {
        "generated_at": now.isoformat(),
        "mode": mode,
        "entries_checked": len(entries),
        "checks": checks,
        "summary": {"problems": problems,
                    "warnings": len(license_warnings),
                    "healthy": problems == 0},
        "completeness_check": patrol_cfg.get("completeness_check", False),
    }
    return report, (1 if problems else 0)


def main() -> None:
    ap = argparse.ArgumentParser(description="F7 语料库自检巡检")
    ap.add_argument("--mode", choices=["quick", "full"], help="覆盖 config patrol.hash_mode")
    ap.add_argument("--completeness", action="store_true",
                    help="科目完整性校验（预留，未启用）")
    ap.add_argument("--corpus", default=str(_cfg.corpus_root()))
    a = ap.parse_args()
    if a.completeness:
        log.info("[F7] --completeness 为预留功能（G4），语料库完全构建后启用；本次跳过。")

    manifest = MANIFEST
    report, code = run_patrol(manifest, Path(a.corpus), mode=a.mode)
    out = Path(a.corpus) / "_patrol_report.json"
    out.write_text(json.dumps(report, ensure_ascii=False, indent=1), encoding="utf-8")

    ck = report["checks"]
    if ck["manifest_error"]:
        log.error(f"[F7] 总清单 {manifest} 无法用于巡检（{ck['manifest_error']}）。"
                  "首次建库请先完成收件与首篇登记，已有库请停止更新并核对同版清单和原件。")
    log.info(f"[F7] 巡检 {report['entries_checked']} 条（mode={report['mode']}）")
    log.info(f"  ① inbox 待处理: {len(ck['inbox_pending'])}")
    log.info(f"  ② 缺失 {len(ck['integrity']['missing'])} / size 不符 "
          f"{len(ck['integrity']['size_mismatch'])} / hash 不符 {len(ck['integrity']['hash_mismatch'])}")
    log.info(f"  ③ license 异常: {len(ck['license_invalid'])}"
             f" / 特批警告（督促换源）: {len(ck.get('license_warnings', []))}")
    log.info(f"  ④ 标签不完整: {len(ck['tag_incomplete'])}")
    log.info(f"  ⑤ 周期到期提醒: {len(ck['cycles_due'])}")
    log.info(f"  ⑥ 粒度违规（告警）: {len(ck['granularity'])}")
    for x in ck["cycles_due"][:6]:
        log.info(f"      - {x}")
    log.info(f"[F7] 报告 → {out}")
    sys.exit(code)


if __name__ == "__main__":
    setup_logging()
    sys.exit(main())
