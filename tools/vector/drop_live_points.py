#!/usr/bin/env python3
"""drop_live_points.py —— 按 corpus_id 清现行稠密点，不归档、不删账本文件。

显式清空一篇时使用。重切换版请在独立副本使用 build_index --corpus ID --replace。
archive_vectors --drop-live 会把书撤出生产库，不是本工具。

用法：
  python -m tools.vector.drop_live_points --corpus ID
  python -m tools.vector.drop_live_points --corpus ID --apply
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from tools.vector.archive.archive_vectors import _drop_live_dense  # noqa: E402
from tools.vector.index_recipe import (  # noqa: E402
    qdrant_manifest_path,
    resolve as resolve_recipe,
)
from tools.vector.scope import read_jsonl  # noqa: E402


def main() -> int:
    ap = argparse.ArgumentParser(
        description="按 corpus_id 删除现行 Qdrant 点。默认不写。")
    ap.add_argument("--corpus", action="append", default=[], help="corpus_id，可重复")
    ap.add_argument("--apply", action="store_true", help="真正删除")
    a = ap.parse_args()
    if not a.corpus:
        ap.error("至少给一个 --corpus")
    recipe = resolve_recipe(repo=ROOT)
    rows = {
        str(r["corpus_id"]): r
        for r in read_jsonl(qdrant_manifest_path(recipe.index_id, repo=ROOT))
    }
    failed = 0
    for cid in a.corpus:
        row = rows.get(cid)
        if row is None:
            print(f"[fail] qdrant 账没有 {cid}", file=sys.stderr)
            failed += 1
            continue
        coll = str(row["qdrant_collection"])
        n = row.get("n_points")
        mode = "apply" if a.apply else "dry-run"
        print(f"[{mode}] {cid}  collection={coll}  old_n={n}")
        if a.apply:
            _drop_live_dense(ROOT, collection=coll, corpus_id=cid)
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
