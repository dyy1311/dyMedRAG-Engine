#!/usr/bin/env python3
"""detect_blocks_L5_L6.py — ① 解析：文献 ingest 行 → A11 v0（只标记行区间，不删/不复制原文）。

产物（与 L1/L4 **完全同构**，spec 0010 §6.0 C-5）：
    chunk/segment/{l5_literature,l6_literature}/{stem}.blocks.jsonl
    `stem = ingest 文件名 stem`（如 `PMC10003138`），路径由 `pipeline.a11_path()` 计算，不另立规则。
    字段：`corpus_id / content_type / line_start / line_end / rule_id / decided_by / confidence / note`
    （+ 仅 blank 集合行的 `line_ranges`；v0 **不写** `provenance`，那是 ④ 放回的留痕）。

规则来源：`rules_L5_L6.segment_lines`（LIT-0~LIT-6 + 表格复用 `R-7`），参数读
`chunk_config.yaml → l5_6.rules`；本模块只做「装配 + 校验 + 原子写 + 归档」。

约束：区间无缝覆盖 `[1, line_count]`（I-16）；`ingest` 零改写；`--dry-run` 默认；
`--verify` 只读重算比对（v0 阶段无台账回放，四台账尚不存在）。
退出码：0 通过 / 1 发现项（覆盖、契约、指纹、复核不一致）/ 2 用法错误。
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

from tools.chunk import config as cc
from tools.chunk.L5_6 import rules_L5_L6 as rules
from tools.chunk.L5_6 import scope_L5_L6 as sc
from tools.chunk.L5_6 import source_L5_L6 as src
from tools.chunk.manifest import store
from tools.chunk.qa import apply as ap
from tools.chunk.qa import hashchain as hc
from tools.chunk.qa import lifecycle as lc
from tools.chunk.qa import pipeline as pl
from tools.chunk.segment import detect_blocks as dc
from tools.chunk.segment import source as base

FIELDS: tuple[str, ...] = dc.FIELDS


def build_sidecar(doc: src.LitSource, lines: list[str],
                  cfg: dict[str, float | int] | None = None) -> list[dict]:
    """纯函数：文献行 → A11 v0 行（8 字段 + blank 的 `line_ranges`），含契约与覆盖校验。"""
    if len(lines) != doc.line_count:
        raise src.SourceErrorL56(
            f"行数不一致：指纹期 {doc.line_count} / 本次 {len(lines)}（文件在枚举后被改动，拒绝产出）")
    blocks = rules.segment_lines(lines, cfg=cfg)
    rows: list[dict] = []
    for b in blocks:
        row = {"corpus_id": doc.corpus_id}
        row.update({k: getattr(b, k) for k in FIELDS[1:]})
        if b.line_ranges:
            row["line_ranges"] = [list(r) for r in b.line_ranges]
        rows.append(row)
    dc.validate_rows(rows)          # 契约 + 枚举 + line_ranges 形状
    _assert_covered(rows, doc.line_count)
    return rows


def _assert_covered(rows: list[dict], line_count: int) -> None:
    """I-16：内容行区间 ∪ blank 集合行 = `[1, line_count]`，且两两不交。"""
    covered: list[int] = []
    for row in rows:
        if row.get("line_ranges"):
            for s, e in row["line_ranges"]:
                covered.extend(range(int(s), int(e) + 1))
        else:
            covered.extend(range(int(row["line_start"]), int(row["line_end"]) + 1))
    if sorted(covered) != list(range(1, line_count + 1)):
        dup = len(covered) - len(set(covered))
        raise rules.BlockCoverageError(
            f"覆盖不满足 I-16：行数 {line_count}，覆盖 {len(set(covered))}，重复 {dup}")


def _archive_if_exists(doc: src.LitSource, seg_dir: Path, run: str, keep: int) -> None:
    """覆盖前归档旧 A11 与四台账（与 L1/L4 同口径，失败即中止）。"""
    old = [pl.a11_path(doc, seg_dir), *pl.ledger_paths(doc, seg_dir).values()]
    if any(p.exists() for p in old):
        lc.archive_corpus(Path(seg_dir).parent, run, doc.corpus_id, old)
        lc.prune_archives(Path(seg_dir).parent, keep)


def run(*, corpus: str | None = None, group: str | None = None, new_only: bool = False,
        changed_only: bool = False, all_docs: bool = False, apply: bool = False,
        force: bool = False, ingest_root: Path | None = None,
        manifest_path: Path | None = None, segment_dir: Path | None = None,
        chunk_root: Path | None = None, chunk_rows: list[dict] | None = None,
        layers: tuple[str, ...] = ("L5", "L6"),
        cfg: dict[str, float | int] | None = None) -> dict:
    """按范围产出 A11 v0；`apply=False` 只算不写。"""
    seg_dir = Path(segment_dir) if segment_dir else cc.dir("segment")
    root = Path(chunk_root) if chunk_root else Path(seg_dir).parent
    cfg = cfg or rules.rules_config()
    rows_input = chunk_rows if chunk_rows is not None else store.read(store.default_path(root))
    scope = sc.resolve(corpus=corpus, group=group, new_only=new_only,
                       changed_only=changed_only, all_docs=all_docs,
                       ingest_root=ingest_root, manifest_path=manifest_path,
                       chunk_root=root, chunk_rows=rows_input, force=force, layers=layers)
    run_id = lc.run_id()
    keep = int(cc.run_section().get("archive_keep", 3))
    files: list[str] = []
    rows_n = 0
    for doc in scope.to_process:
        lines = src.read_source(doc)
        rows = build_sidecar(doc, lines, cfg)
        path = pl.a11_path(doc, seg_dir)
        if apply:
            _archive_if_exists(doc, seg_dir, run_id, keep)
            dc.write_sidecar(path, rows)     # 原子写 + 同输入逐字节一致
            hc.open_baseline(path, corpus_id=doc.corpus_id, source_path=doc.rel_path,
                             input_sha256=doc.sha256, chunk_root=root)
            files.append(str(path))
        rows_n += len(rows)
    return {"scope": scope, "files": files, "rows": rows_n, "run_id": run_id,
            "applied": bool(apply)}


def verify_doc(doc: src.LitSource, seg_dir: Path,
               cfg: dict[str, float | int] | None = None) -> list[str]:
    """只读复核：重算 v0 与磁盘逐行比对（v0 阶段无台账回放）。"""
    try:
        rows = build_sidecar(doc, src.read_source(doc), cfg)
    except (src.SourceErrorL56, base.SourceError, ValueError) as exc:
        return [f"重算失败：{exc}"]
    return dc.verify_sidecar(pl.a11_path(doc, seg_dir), rows)


# ---------------------------------------------------------------- CLI


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="python -m tools.chunk.L5_6.detect_blocks_L5_L6",
        description="① 解析：L5/L6 文献 → A11 v0（只标记行区间，不写正文副本）")
    scope_g = p.add_mutually_exclusive_group()
    scope_g.add_argument("--corpus", help="单个 corpus_id")
    scope_g.add_argument("--group", help="文献组（l5_literature / l6_literature）")
    scope_g.add_argument("--new-only", action="store_true", help="只处理 A13 无行的新篇")
    scope_g.add_argument("--changed-only", action="store_true", help="只处理指纹变化篇")
    scope_g.add_argument("--all", dest="all_docs", action="store_true", help="全部（默认）")
    mode = p.add_mutually_exclusive_group()
    mode.add_argument("--dry-run", action="store_true", help="只出计划与块数（默认）")
    mode.add_argument("--apply", action="store_true", help="写出 A11 sidecar")
    mode.add_argument("--verify", action="store_true", help="只读复核（重算比对）")
    p.add_argument("--force", action="store_true", help="忽略 ready+unchanged")
    p.add_argument("--layer", choices=("L5", "L6"), action="append", help="只处理某层（可重复）")
    p.add_argument("--root", help="corpus/ingest 目录（默认 corpus_config）")
    p.add_argument("--manifest", help="A1 docs/MANIFEST.json（默认 corpus_config）")
    p.add_argument("--segment-dir", help="chunk/segment 目录（默认 chunk_config）")
    return p


def _resolve_from_args(args, seg_dir: Path) -> sc.LitScope:
    root = Path(seg_dir).parent
    return sc.resolve(corpus=args.corpus, group=args.group, new_only=args.new_only,
                      changed_only=args.changed_only, all_docs=args.all_docs,
                      ingest_root=Path(args.root) if args.root else None,
                      manifest_path=Path(args.manifest) if args.manifest else None,
                      chunk_root=root,
                      chunk_rows=store.read(store.default_path(root)),
                      force=args.force,
                      layers=tuple(args.layer or ("L5", "L6")))


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    seg_dir = Path(args.segment_dir) if args.segment_dir else cc.dir("segment")
    try:
        if args.verify:
            scope = _resolve_from_args(args, seg_dir)
            print(sc.format_plan(scope, limit=5))
            bad = 0
            for doc in scope.to_process:
                issues = verify_doc(doc, seg_dir)
                for msg in issues:
                    print(f"[verify] {doc.corpus_id}: {msg}", file=sys.stderr)
                bad += 1 if issues else 0
            print(f"[verify] {len(scope.to_process)} 篇，异常 {bad} 篇")
            return 1 if bad else 0
        result = run(corpus=args.corpus, group=args.group, new_only=args.new_only,
                     changed_only=args.changed_only, all_docs=args.all_docs,
                     apply=args.apply, force=args.force,
                     ingest_root=Path(args.root) if args.root else None,
                     manifest_path=Path(args.manifest) if args.manifest else None,
                     segment_dir=seg_dir,
                     layers=tuple(args.layer or ("L5", "L6")))
    except sc.ScopeError as exc:
        print(f"[usage] {exc}", file=sys.stderr)
        return 2
    except (src.SourceErrorL56, base.SourceError, ValueError) as exc:
        print(f"[fail] {exc}", file=sys.stderr)
        return 1
    scope = result["scope"]
    print(sc.format_plan(scope, limit=5))
    verb = "apply" if args.apply else "dry-run"
    print(f"[{verb}] {len(scope.to_process)} 篇 / {result['rows']} 块"
          + (f" / {len(result['files'])} 文件" if result["applied"] else ""))
    return sc.exit_code(scope)


if __name__ == "__main__":
    raise SystemExit(main())
