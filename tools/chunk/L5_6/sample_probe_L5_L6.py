#!/usr/bin/env python3
"""sample_probe_L5_L6.py — **临时抽查器**（dev-only，③ 落地后下线）。

用途：从已落盘的 A11 v0 里**随机抽查** body 单元，带上下文打印，供人工快速发现规则盲区
（漏判标题、残留表格/声明、离题段），据此再回到 `rules_L5_L6.py` 补规则并补正负例测试。

只读：不写 A11/A13，不改 corpus；抽样用**确定性 seed**（同 pool + 同 seed ⇒ 同结果）。

典型用法：
    python -m tools.chunk.L5_6.sample_probe_L5_L6 --n 60 --seed 1
    python -m tools.chunk.L5_6.sample_probe_L5_L6 --layer L6 --n 40 --stratum short
    python -m tools.chunk.L5_6.sample_probe_L5_L6 --n 40 --grep '[0-9]' --out /tmp/probe.md
"""
from __future__ import annotations

import argparse
import json
import random
import re
import sys
from pathlib import Path

from tools.chunk import config as cc
from tools.chunk.L5_6 import source_L5_L6 as src
from tools.corpus import config as corpus_cfg


def _a11_files(seg_dir: Path, layers: tuple[str, ...]) -> list[Path]:
    out: list[Path] = []
    for layer in layers:
        out.extend(sorted((seg_dir / src.GROUPS[layer]).glob("*.blocks.jsonl")))
    return out


def _pool(seg_dir: Path, layers: tuple[str, ...]) -> list[dict]:
    """body 单元池：一行 = 一个 body 块（含 corpus_id / 行区间 / 字符数）。"""
    pool: list[dict] = []
    for path in _a11_files(seg_dir, layers):
        for line in path.read_text(encoding="utf-8").splitlines():
            if not line.strip():
                continue
            row = json.loads(line)
            if row.get("content_type") != "body":
                continue
            pool.append({"path": path, "row": row,
                         "chars": 0})          # chars 由调用方按需补（避免无谓读大盘）
    return pool


def _ingest_map() -> dict[str, str]:
    """corpus_id → ingest 相对路径（复用 A2 倒推，不猜文件名）。"""
    return {cid: meta["input_path"] for cid, meta in src.disease_index().items()}


def sample(*, seg_dir: Path, layers: tuple[str, ...], n: int, seed: int,
           stratum: str = "all", grep: str | None = None,
           max_chars: int | None = None) -> list[dict]:
    """确定性抽样：先按 (corpus_id,line_start) 排序做池，再 `Random(seed).sample`。"""
    pool = _pool(seg_dir, layers)
    if not pool:
        return []
    ing = _ingest_map()
    cache: dict[str, list[str]] = {}
    for item in pool:
        row = item["row"]
        rel = ing.get(row["corpus_id"])
        if not rel:
            continue
        if rel not in cache:
            cache[rel] = (corpus_cfg.corpus_root() / rel).read_text(encoding="utf-8").splitlines()
        lines = cache[rel]
        text = "\n".join(lines[row["line_start"] - 1:row["line_end"]])
        item["chars"] = len(text)
        item["text"] = text
        item["lines"] = lines
        item["rel"] = rel
    pool = [p for p in pool if "text" in p]
    if stratum == "short":
        pool = [p for p in pool if p["chars"] <= 120]
    elif stratum == "long":
        pool = [p for p in pool if p["chars"] > 120]
    if grep:
        rx = re.compile(grep)
        pool = [p for p in pool if rx.search(p["text"])]
    if max_chars:
        pool = [p for p in pool if p["chars"] <= max_chars]
    pool.sort(key=lambda p: (p["row"]["corpus_id"], int(p["row"]["line_start"])))
    rnd = random.Random(seed)
    return rnd.sample(pool, min(n, len(pool)))


def render(items: list[dict], *, context: int = 2) -> str:
    out: list[str] = []
    for k, item in enumerate(items, 1):
        row, lines = item["row"], item["lines"]
        s, e = int(row["line_start"]), int(row["line_end"])
        out.append(f"### [{k}] {row['corpus_id']}  L{s}-{e}  ({item['chars']} 字)  {row['rule_id']}")
        for i in range(max(1, s - context), s):
            out.append(f"   {i:>5} | {lines[i - 1][:160]}")
        for i in range(s, e + 1):
            out.append(f"   {i:>5} > {lines[i - 1][:160]}")
        for i in range(e + 1, min(len(lines), e + context) + 1):
            out.append(f"   {i:>5} | {lines[i - 1][:160]}")
        out.append("")
    return "\n".join(out)


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="python -m tools.chunk.L5_6.sample_probe_L5_L6",
                                description="临时抽查器：随机抽 body 单元看规则盲区（只读）")
    p.add_argument("--n", type=int, default=40, help="抽样条数（默认 40）")
    p.add_argument("--seed", type=int, default=None, help="随机种子（默认取 l5_6.qa.body_sample_seed）")
    p.add_argument("--layer", choices=("L5", "L6"), action="append", help="只抽某层（可重复）")
    p.add_argument("--stratum", choices=("all", "short", "long"), default="all",
                   help="分层：short ≤120 字 / long >120 字（默认 all）")
    p.add_argument("--grep", help="只抽正文匹配该正则的单元")
    p.add_argument("--max-chars", type=int, help="只抽字符数 ≤N 的单元")
    p.add_argument("--context", type=int, default=2, help="上下文行数（默认 2）")
    p.add_argument("--segment-dir", help="chunk/segment 目录（默认 chunk_config）")
    p.add_argument("--out", help="写入文件（默认 stdout）")
    return p


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    seg_dir = Path(args.segment_dir) if args.segment_dir else cc.dir("segment")
    seed = args.seed if args.seed is not None else int(cc.load()["l5_6"]["qa"]["body_sample_seed"])
    items = sample(seg_dir=seg_dir, layers=tuple(args.layer or ("L5", "L6")),
                   n=args.n, seed=seed, stratum=args.stratum,
                   grep=args.grep, max_chars=args.max_chars)
    if not items:
        print("[probe] 池为空或筛选后无样本", file=sys.stderr)
        return 1
    text = render(items, context=args.context)
    head = f"# 抽查 {len(items)} 条（seed={seed}, stratum={args.stratum}）\n\n"
    if args.out:
        Path(args.out).write_text(head + text, encoding="utf-8")
        print(f"[probe] {len(items)} 条 → {args.out}")
    else:
        print(head + text)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
