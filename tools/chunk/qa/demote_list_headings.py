#!/usr/bin/env python3
"""demote_list_headings.py —— 把审核误抬成 heading 的编号列表改回 body。

heading_gov 已把 `# 1. xxx` 写成正文列表。① 通常不再标 heading。
②③ 模型仍常把 `1. 指向性 …` 整段判成 heading，structure.py 的 `_NUM1`
再抬成章。不要改 structure.py：改 A11 类型，再走 hashchain 封口。

用法：
  python -m tools.chunk.qa.demote_list_headings --corpus ID
  python -m tools.chunk.qa.demote_list_headings --corpus ID --apply
"""
from __future__ import annotations

import argparse
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from tools.chunk import config as cc  # noqa: E402
from tools.chunk.manifest import store  # noqa: E402
from tools.chunk.qa import apply as ap  # noqa: E402
from tools.chunk.qa import hashchain as hc  # noqa: E402
from tools.corpus import config as corpus_cfg  # noqa: E402

NUM1 = re.compile(r"^\d+\.\s")


def _ingest_lines(rel: str) -> list[str]:
    path = corpus_cfg.corpus_root() / rel
    if not path.is_file():
        raise FileNotFoundError(f"ingest 不存在: {path}")
    return path.read_text(encoding="utf-8").splitlines()


def plan_one(row: dict) -> tuple[list[dict], int]:
    """返回（新 A11 行, 改写条数）。"""
    chunk_root = cc.chunk_root()
    a11 = chunk_root / str(row["blocks_path"])
    lines = _ingest_lines(str(row["input_path"]))
    blocks = ap.read_rows(a11)
    n = 0
    out: list[dict] = []
    for block in blocks:
        raw = lines[int(block["line_start"]) - 1]
        text = raw.replace("\u2002", " ").strip()
        if (
            block.get("content_type") == "heading"
            and not text.startswith("#")
            and NUM1.match(text)
        ):
            item = dict(block)
            item["content_type"] = "body"
            item["decided_by"] = "rule"
            item["rule_id"] = "heading_gov_list"
            item["note"] = "编号列表不得抬章"
            n += 1
            out.append(item)
        else:
            out.append(block)
    return out, n


def apply_one(row: dict, *, write: bool) -> dict:
    cid = str(row["corpus_id"])
    out, n = plan_one(row)
    rec = {"corpus_id": cid, "flipped": n, "wrote": False, "version_id": ""}
    if not write:
        return rec
    if n == 0:
        return rec
    chunk_root = cc.chunk_root()
    a11 = chunk_root / str(row["blocks_path"])
    ap.write_rows(a11, out)
    source = str(row.get("a11_sha256") or "")
    result = hc.refresh(
        a11=a11,
        paths=hc._paths_for(a11),
        manifest_path=store.default_path(chunk_root),
        source_sha256=source,
        chunk_root=chunk_root,
    )
    rec["wrote"] = True
    rec["version_id"] = str(result.get("version_id") or "")
    return rec


def main() -> int:
    ap_ = argparse.ArgumentParser(
        description="编号列表 heading → body，再 hashchain 封口。默认不写盘。")
    ap_.add_argument("--corpus", action="append", default=[], help="corpus_id，可重复")
    ap_.add_argument("--apply", action="store_true", help="改 A11 并封口")
    a = ap_.parse_args()
    if not a.corpus:
        ap_.error("至少给一个 --corpus")
    chunk_root = cc.chunk_root()
    by_id = {str(r["corpus_id"]): r for r in store.read(store.default_path(chunk_root))}
    failed = 0
    for cid in a.corpus:
        row = by_id.get(cid)
        if row is None:
            print(f"[fail] 总账没有 {cid}", file=sys.stderr)
            failed += 1
            continue
        try:
            rec = apply_one(row, write=a.apply)
        except (OSError, ValueError) as exc:
            print(f"[fail] {cid}: {exc}", file=sys.stderr)
            failed += 1
            continue
        mode = "apply" if a.apply else "dry-run"
        print(f"[{mode}] {cid}  flipped={rec['flipped']}  version={rec['version_id']}")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
