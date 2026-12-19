#!/usr/bin/env python3
"""scan_dirty.py —— 扫 vector/unit 的 lv1，标出编号列表假章。

hang() 读的是 unit，不是 ingest。verify_tree 只能量 ingest 仿真树。
两套都要看：ingest 干净而 unit 仍脏，通常是审核把 `1. xxx` 抬成 heading。

用法：
  python -m tools.wiki.scan_dirty
  python -m tools.wiki.scan_dirty --book 诊断学
  python -m tools.wiki.scan_dirty --json

不改 structure.py。英文指南真编号章（1. INTRODUCTION）单独计数，不自动当脏。
"""
from __future__ import annotations

import argparse
import json
import re
import sys
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

UNIT_ROOT = ROOT / "vector" / "unit"
NUM1 = re.compile(r"^\d+\.\s")
NUM1_EN = re.compile(r"^\d+\.\s+[A-Z]")
CJK = re.compile(r"[\u4e00-\u9fff]")
BOILER = re.compile(
    r"(Learning Objective|External Website|版权所有|编委|Preface|Answer Key|Index$)",
    re.I,
)


def _rows(path: Path) -> list[dict]:
    return [json.loads(x) for x in path.read_text(encoding="utf-8").splitlines() if x.strip()]


def classify(title: str) -> str:
    """lv1 标题归类：num1_zh 是人卫假章；num1_en 可能是真编号章。"""
    t = (title or "").replace("\u2002", " ").strip()
    if BOILER.search(t):
        return "boilerplate"
    if NUM1.match(t) and CJK.search(t):
        return "num1_zh"
    if NUM1_EN.match(t):
        return "num1_en"
    return "ok"


def scan_file(path: Path) -> dict:
    rows = _rows(path)
    lv1 = [r for r in rows if int(r.get("unit_level") or 0) == 1]
    counts = Counter(classify(str(r.get("unit_title") or "")) for r in lv1)
    samples = [
        str(r.get("unit_title") or "")[:80]
        for r in lv1
        if classify(str(r.get("unit_title") or "")) == "num1_zh"
    ][:6]
    cid = ""
    if rows:
        cid = str(rows[0].get("corpus_id") or path.stem)
    dirty = int(counts.get("num1_zh") or 0) + int(counts.get("boilerplate") or 0)
    return {
        "corpus_id": cid,
        "path": str(path.relative_to(ROOT)),
        "units": len(rows),
        "lv1": len(lv1),
        "num1_zh": int(counts.get("num1_zh") or 0),
        "num1_en": int(counts.get("num1_en") or 0),
        "boilerplate": int(counts.get("boilerplate") or 0),
        "dirty": dirty > 0,
        "samples": samples,
    }


def main() -> int:
    ap = argparse.ArgumentParser(description="扫 vector/unit lv1 编号列表假章")
    ap.add_argument("--src", default=str(UNIT_ROOT), help="unit 根目录")
    ap.add_argument("--book", help="corpus_id 或文件名片段")
    ap.add_argument("--json", action="store_true", help="stdout JSON")
    a = ap.parse_args()
    root = Path(a.src)
    files = sorted(root.rglob("*.jsonl"))
    recs = []
    for path in files:
        rec = scan_file(path)
        if a.book and a.book not in rec["corpus_id"] and a.book not in path.name:
            continue
        recs.append(rec)
    if a.json:
        print(json.dumps(recs, ensure_ascii=False, indent=1))
        return 0 if recs else 1
    dirty_n = 0
    for rec in recs:
        flag = "DIRTY" if rec["dirty"] else "ok   "
        if rec["dirty"]:
            dirty_n += 1
        print(
            f"[{flag}] {rec['corpus_id']}  lv1={rec['lv1']}  "
            f"num1_zh={rec['num1_zh']} num1_en={rec['num1_en']} "
            f"boiler={rec['boilerplate']}"
        )
        for sample in rec["samples"]:
            print(f"         {sample}")
    print(f"\n{len(recs)} 篇 / 脏 {dirty_n}")
    return 0 if recs else 1


if __name__ == "__main__":
    sys.exit(main())
