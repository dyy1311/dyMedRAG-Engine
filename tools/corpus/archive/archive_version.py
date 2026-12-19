#!/usr/bin/env python3
"""archive_version.py — F5 版本归档工具（L1/L3/L4 换版旧版软删除归档）

语义（维护文档 6.3 + spec 0004 5.6 同构）：
  新版本入库时，旧版**不做物理删除**，mv 到 archive/{组}/ 并在归档
  manifest 记录替换关系。与文献归档的差异：对象多为 PDF/XML 二进制
  **不可注入头部标签**，故**文件字节零修改**，软删除语义由
  archive_manifest.jsonl 记录承载（单指纹即可——mv 不改字节）。

用法：
  python tools/corpus/archive/archive_version.py \
      --old raw/l1_nutrition/Nutrition_2023.pdf \
      --new raw/l1_nutrition/Nutrition_2026.pdf \
      --reason "2026 新版替换" [--apply]      # 默认 dry-run

归档后提示重跑：
  python tools/corpus/manifest/update_manifest.py          # MANIFEST 清失效 path
  python tools/corpus/manifest/build_lifecycle_index.py    # lifecycle 合并保留历史态
"""
from __future__ import annotations

import argparse
import hashlib
import json
import re
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT))

from tools.corpus import config as _cfg  # noqa: E402
from tools.corpus.manifest.build_lifecycle_index import GROUP_PREFIX  # noqa: E402
from tools.corpus.log import get_logger, setup_logging  # noqa: E402
log = get_logger(__name__)



def _norm_id(s: str) -> str:
    return re.sub(r"_+", "_", re.sub(r"[^a-z0-9]+", "_", s.lower())).strip("_")


def _sha256(p: Path) -> str:
    h = hashlib.sha256()
    with p.open("rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def archive_version(corpus_root: Path, old_rel: str, new_rel: str = "",
                    reason: str = "", apply: bool = False) -> dict:
    """旧版软删除归档。返回报告 dict（dry-run 与 apply 共用）。

    - old_rel：相对 corpus/ 的旧版路径（须存在于 raw/{组}/ 等正式目录）；
    - 组从路径第二段推导（raw/l1_nutrition/x.pdf → l1_nutrition）；
    - mv 到 archive/{组}/，追加 archive/{组}/archive_manifest.jsonl；
    - 幂等：源不存在 + 目标存在 → skipped=True，不重复记录。
    """
    src = corpus_root / old_rel
    if not src.exists():
        if apply and len(old_rel.split("/")) > 1:
            parts = old_rel.split("/")
            if (corpus_root / "archive" / parts[1] / src.name).exists():
                return {"skipped": True, "origin_path": old_rel}
        raise FileNotFoundError(f"旧版不存在: {old_rel}")
    parts = old_rel.split("/")
    if len(parts) < 3:
        raise ValueError(f"路径须形如 raw/{{组}}/{{文件}}: {old_rel}")
    group = parts[1]
    if group not in GROUP_PREFIX:
        raise ValueError(f"无法识别语料组（无 corpus_id 前缀映射）: {group}")
    archive_rel = f"archive/{group}/{src.name}"
    dest = corpus_root / archive_rel
    corpus_id = f"{GROUP_PREFIX[group]}-{_norm_id(src.stem)}"
    record = {
        "corpus_id": corpus_id,
        "record_type": "version_superseded",
        "superseded_by": new_rel,
        "reason": reason,
        "archived_at": datetime.now(timezone(timedelta(hours=8))).isoformat(),
        "origin_path": old_rel,
        "archive_path": archive_rel,
        "sha256": _sha256(src),   # 字节零修改：单指纹（与文献归档双 sha256 的差异如实记录）
    }
    if not apply:
        return record
    dest.parent.mkdir(parents=True, exist_ok=True)
    src.rename(dest)
    am = dest.parent / "archive_manifest.jsonl"
    rows = []
    if am.exists():
        rows = [json.loads(l) for l in am.read_text(encoding="utf-8").splitlines() if l.strip()]
    if not any(r.get("origin_path") == old_rel
               and r.get("record_type") == "version_superseded" for r in rows):
        rows.append(record)
    am.write_text("\n".join(json.dumps(r, ensure_ascii=False) for r in rows) + "\n",
                  encoding="utf-8")
    return record


def main() -> None:
    ap = argparse.ArgumentParser(description="F5 版本归档（旧版软删除）")
    ap.add_argument("--old", required=True, help="旧版相对 corpus 路径（raw/{组}/{文件}）")
    ap.add_argument("--new", default="", help="新版路径（记录 superseded_by）")
    ap.add_argument("--reason", default="", help="替换原因")
    ap.add_argument("--apply", action="store_true", help="执行归档（默认 dry-run）")
    ap.add_argument("--corpus", default=str(_cfg.corpus_root()))
    a = ap.parse_args()
    r = archive_version(Path(a.corpus), a.old, new_rel=a.new, reason=a.reason,
                        apply=a.apply)
    mode = "APPLY" if a.apply else "DRY-RUN"
    log.info(f"[F5] {mode}: {r.get('origin_path', a.old)} -> {r.get('archive_path', '(已归档，跳过)')}"
          f"（corpus_id={r.get('corpus_id', '-')}）")
    if not a.apply:
        log.info("[hint] 确认后加 --apply 执行；归档后重跑 update_manifest.py 与 build_lifecycle_index.py")


if __name__ == "__main__":
    setup_logging()
    sys.exit(main())
