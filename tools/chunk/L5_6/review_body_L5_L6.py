#!/usr/bin/env python3
"""review_body_L5_L6.py — ②-2 文献层 body 审核（统一抽查）与同类扩查。

设计（spec 0010 §6.9，2026-10-29 裁决）：
  - **全 body 统一抽查**（`--kind whole_body`）：不分长短，每篇按
    `l5_6.qa.body_sample_per_doc`（默认 12）随机抽 body 单元（seed + corpus_id 确定性），
    `sample_kind="whole_body"`；
  - **同类扩查**（`--kind expansion`）：由上一轮台账 `final_content_type ∈
    l5_6.qa.expansion_targets`（默认 3 类）触发，同作品未审单元按 n-gram 相似 + 邻近取
    top-K、≤2 轮，`sample_kind="expansion"`；
  - 台账契约完全复用 `qa.ledger`（14 字段 + `ledger_sha256`），文件落
    `chunk/segment/{group}/{stem}.review_body.jsonl`；**本步骤只写台账，不写 A11**（⑤ 才放回）。

复用（不复制）：`review_units.review_units/plan_review_packets/expansion_triggers/run_expansion`、
`qa.llm.run_stage`、`qa.ledger.read/write/seal`、`pipeline.load_rows/ledger_paths/_merge_by_id`。

退出码：0 通过 ｜ 1 单篇失败或台账校验失败 ｜ 2 用法错误。
"""
from __future__ import annotations

import argparse
import random
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from tools.chunk import config as cc
from tools.chunk.L5_6 import scope_L5_L6 as sc
from tools.chunk.L5_6 import source_L5_L6 as src
from tools.chunk.manifest import store
from tools.chunk.qa import hashchain as hc
from tools.chunk.qa import ledger as lg
from tools.chunk.qa import lifecycle as lc
from tools.chunk.qa import llm
from tools.chunk.qa import pipeline as pl
from tools.chunk.qa import review_units as ru
from tools.chunk.qa import telemetry

KINDS = ("whole_body", "expansion")
STAGES = ("review_body", "review_final", "review_guard", "review_unknown")


def qa_cfg() -> dict:
    """`l5_6.qa` + 复用 0012 审核所需键（全部来自配置，无模块常量副本）。"""
    sec = dict(cc.load()["l5_6"]["qa"])
    missing = [k for k in ("body_sample_per_doc", "body_sample_seed",
                           "expansion_targets", "expansion_per_work",
                           "expansion_max_rounds", "expansion_pool_limit",
                           "context_lines", "batch_units_min", "batch_units_max")
               if k not in sec]
    if missing:
        raise KeyError(f"chunk_config.yaml → l5_6.qa 缺键: {missing}")
    return sec


def select_sampled(units: list, *, corpus_id: str, cfg: dict) -> list:
    """统一抽查：每篇 `body_sample_per_doc` 个，`(seed, corpus_id)` 确定性。"""
    n = int(cfg["body_sample_per_doc"])
    rnd = random.Random(f"{cfg['body_sample_seed']}:{corpus_id}")
    picked = rnd.sample(units, min(n, len(units)))
    return sorted(picked, key=lambda u: u.span)


def review_one(doc: src.LitSource, *, cfg: dict, segment_dir: Path,
               kinds: tuple[str, ...] = KINDS,
               complete=None, workers: int = 1) -> dict:
    """单篇：抽查送审 + 扩查闭环 → 写 `review_body` 台账（只写台账）。"""
    rows = pl.load_rows(doc, segment_dir)
    lines = src.read_source(doc)
    sha = hc.baseline_pointer(pl.a11_path(doc, segment_dir))
    common = dict(corpus_id=doc.corpus_id, group=doc.group,
                  source_path=doc.rel_path, input_sha256=doc.sha256)
    path = pl.ledger_paths(doc, segment_dir)["review_body"]

    merged = [row for row in lg.read_ledger(path) if row.get("blocks_sha256") == sha]
    units = ru.review_units(lines, rows)
    stats: dict[str, dict] = {}
    produced = 0

    if "whole_body" in kinds:
        selected = select_sampled(units, corpus_id=doc.corpus_id, cfg=cfg)
        packets = ru.plan_review_packets(lines=lines, rows=rows, units=selected,
                                         sample_kind="whole_body", cfg=cfg,
                                         baseline_sha256=sha, **common)
        new_rows, stat = llm.run_stage("review_body", packets,
                                       complete=complete, workers=workers)
        stats["whole_body"] = stat
        produced += len(new_rows)
        merged = pl._merge_by_id(merged, new_rows)  # pyright: ignore[reportPrivateUsage]

    expansion_report: dict = {"rounds": [], "closed": None}
    if "expansion" in kinds:
        triggers = ru.expansion_triggers(merged, cfg=cfg)
        reviewed = {(int(r["line_start"]), int(r["line_end"])) for r in merged}
        positive = next((r for r in merged
                         if r.get("final_content_type") in triggers), None)
        if triggers:
            exp_rows, expansion_report = ru.run_expansion(
                lines=lines, rows=rows, cfg=cfg, baseline_sha256=sha, **common,
                trigger_types=triggers, reviewed=reviewed, positive_sample=positive,
                review=lambda packets: llm.run_stage("review_body", packets,
                                                     complete=complete,
                                                     workers=workers)[0])
            produced += len(exp_rows)
            merged = pl._merge_by_id(merged, exp_rows)  # pyright: ignore[reportPrivateUsage]

    lg.write_ledger(path, merged)
    # 生成即封行哈希。run() 里再封一次只是把 blocks 指针对齐基准，结果相同。
    hc.seal_ledger(path, sha)
    return {"corpus_id": doc.corpus_id, "rows": len(merged), "produced": produced,
            "units": len(units), "stats": stats, "expansion": expansion_report,
            "ledger": str(path)}


def _already_reviewed(doc: src.LitSource, segment_dir: Path) -> bool:
    """同基线台账已有行 → 视为已审（分阶段续跑用，避免重复计费）。"""
    path = pl.ledger_paths(doc, segment_dir)["review_body"]
    if not path.exists():
        return False
    try:
        sha = hc.baseline_pointer(pl.a11_path(doc, segment_dir))
    except hc.HashChainError:
        return False
    return any(row.get("blocks_sha256") == sha for row in lg.read_ledger(path))


def _already_unknown(doc: src.LitSource, segment_dir: Path) -> bool:
    """②-1 是否已跑：台账行的 blocks_sha256 等于当前 A11 行序列哈希。"""
    path = pl.ledger_paths(doc, segment_dir)["review_unknown"]
    if not path.exists():
        return False
    sha = _a11_anchor(doc, segment_dir)
    return any(row.get("blocks_sha256") == sha for row in lg.read_ledger(path))


def _a11_anchor(doc: src.LitSource, segment_dir: Path) -> str:
    """当前 A11 行序列哈希。未知段可能在解析后被改写，锚点跟盘上这份，不跟过期 baseline。"""
    return lg.rows_sha256(pl.load_rows(doc, segment_dir))


def _unknown_doc(doc: src.LitSource, *, cfg: dict, segment_dir: Path,
                 apply: bool, complete, workers: int) -> dict:
    """有 unknown 行才记账并封 ledger_sha256；没有就不建空文件。"""
    path = pl.ledger_paths(doc, segment_dir)["review_unknown"]
    rows = pl.load_rows(doc, segment_dir)
    lines = src.read_source(doc)
    # 文献放回会把 unknown 行的 rule_id 写成 review_body。送审窗口仍认这些行，不改 A11。
    view = [
        {**row, "rule_id": ru.REVIEW_POOL_RULE}
        if row.get("content_type") == ru.UNKNOWN_TYPE
        and row.get("rule_id") not in {ru.REVIEW_POOL_RULE, "human_exclude"}
        else row
        for row in rows
    ]
    packets = ru.build_unknown_packets(
        lines=lines, rows=view, cfg=cfg, baseline_sha256=_a11_anchor(doc, segment_dir),
        corpus_id=doc.corpus_id, group=doc.group, source_path=doc.rel_path,
        input_sha256=doc.sha256)
    unknown_rows = sum(len(packet.get("units") or []) for packet in packets)
    if not apply:
        return {"dry_run": True, "produced": 0, "packets": len(packets),
                "unknown_rows": unknown_rows}
    if unknown_rows == 0:
        return {"produced": 0, "packets": 0, "unknown_rows": 0}
    anchor = _a11_anchor(doc, segment_dir)
    for packet in packets:
        packet["blocks_sha256"] = anchor
    new_rows, stats = llm.run_stage(
        "review_unknown", packets, complete=complete, workers=workers)
    lg.write_ledger(path, new_rows)
    hc.seal_ledger(path, anchor)
    return {"produced": len(new_rows), "packets": stats.get("packets", 0),
            "unknown_rows": len(new_rows), "stats": stats}


def _already_final(doc: src.LitSource, segment_dir: Path) -> bool:
    """③ 终审是否已做：`review_final` 台账存在且与当前 A11 同基线。"""
    path = pl.ledger_paths(doc, segment_dir)["review_final"]
    if not path.exists():
        return False
    try:
        sha = hc.baseline_pointer(pl.a11_path(doc, segment_dir))
    except hc.HashChainError:
        return False
    return any(row.get("blocks_sha256") == sha for row in lg.read_ledger(path))


def _already_guarded(doc: src.LitSource, segment_dir: Path) -> bool:
    """④ 是否已做：`review_guard` 台账存在且与当前 A11 同基线。"""
    path = pl.ledger_paths(doc, segment_dir)["review_guard"]
    if not path.exists():
        return False
    try:
        sha = hc.final_pointer(pl.a11_path(doc, segment_dir))
    except hc.HashChainError:
        return False
    return any(row.get("blocks_sha256") == sha for row in lg.read_ledger(path))


def _needs_expansion(doc: src.LitSource, segment_dir: Path, cfg: dict) -> bool:
    """扩查是否需要跑：有触发类型且台账尚无 expansion 行。"""
    path = pl.ledger_paths(doc, segment_dir)["review_body"]
    if not path.exists():
        return False
    rows = lg.read_ledger(path)
    if any(row.get("sample_kind") == "expansion" for row in rows):
        return False
    return bool(ru.expansion_triggers(rows, cfg=cfg))


def _record_telemetry(run_id: str, stage: str, item: dict, *, doc: src.LitSource,
                      segment_dir: Path, workers: int) -> None:
    """把本篇调用计数/耗时写 `chunk/.llm_stats.jsonl`（按采样路拆分）。"""
    chunk_root = Path(segment_dir).parent
    stats = item.get("stats") or {}
    if stage == "review_body" and stats and all(isinstance(v, dict) for v in stats.values()):
        for kind, value in stats.items():
            telemetry.record(run_id=run_id, stage=stage, kind=kind,
                             corpus_id=doc.corpus_id, stats=value,
                             workers=workers, chunk_root=chunk_root)
        return
    if isinstance(stats, dict) and stats:
        telemetry.record(run_id=run_id, stage=stage, corpus_id=doc.corpus_id,
                         stats=stats, workers=workers, chunk_root=chunk_root)


def _final_doc(doc: src.LitSource, *, cfg: dict, segment_dir: Path,
               apply: bool, complete, workers: int) -> dict:
    """③ 单篇：只对 `unsure` 条目终审（复用 `pipeline.final_one`）。"""
    if not apply:
        first = {"review_unknown": lg.read_ledger(
                     pl.ledger_paths(doc, segment_dir)["review_unknown"]),
                 "review_body": lg.read_ledger(
                     pl.ledger_paths(doc, segment_dir)["review_body"])}
        return {"dry_run": True, "unsure": len(ru.select_unsure(first))}
    baseline = hc.baseline_pointer(pl.a11_path(doc, segment_dir))
    paths = pl.ledger_paths(doc, segment_dir)
    for name in ("review_unknown", "review_body"):
        hc.ensure_file(paths[name])
    out = pl.final_one(doc, cfg=cfg, segment_dir=segment_dir, baseline_sha256=baseline,
                       complete=complete, workers=workers)
    hc.seal_final_ledger(paths, baseline)
    return {"produced": out["rows"], "unsure": out["units"], "stats": out["stats"]}


def run(scope: sc.LitScope, *, kinds: tuple[str, ...], cfg: dict,
        segment_dir: Path, apply: bool, complete=None, workers: int = 1,
        limit: int | None = None, skip_reviewed: bool = False,
        skip_expanded: bool = False, stage: str = "review_body") -> dict:
    """按范围执行；`limit` 取前 N 篇；`skip_reviewed` 跳过同基线已审篇；
    `skip_expanded` 跳过「无触发类型或已扩查过」的篇（扩查分批续跑用）。"""
    results: dict[str, dict] = {}
    docs = scope.to_process[:limit] if limit else scope.to_process

    if stage == "review_final":
        run_id = lc.run_id()

        def final_task(doc: src.LitSource) -> tuple[str, dict]:
            if skip_reviewed and _already_final(doc, segment_dir):
                return doc.corpus_id, {"skipped": "already_final"}
            try:
                item = _final_doc(doc, cfg=cfg, segment_dir=segment_dir,
                                  apply=apply, complete=complete, workers=1)
            except (ValueError, OSError, lg.LedgerError) as exc:
                return doc.corpus_id, {"status": "failed", "error": str(exc)}
            if apply and "stats" in item:
                _record_telemetry(run_id, "review_final", item, doc=doc,
                                  segment_dir=segment_dir, workers=workers)
            return doc.corpus_id, item

        with ThreadPoolExecutor(max_workers=max(1, min(workers, len(docs) or 1))) as pool:
            finals = dict(pool.map(final_task, docs))
        return {"results": finals, "stage": stage, "run_id": run_id}

    run_id = lc.run_id()

    def review_task(doc: src.LitSource) -> tuple[str, dict]:
        if skip_reviewed and _already_reviewed(doc, segment_dir):
            return doc.corpus_id, {"skipped": "already_reviewed"}
        if skip_expanded and not _needs_expansion(doc, segment_dir, cfg):
            return doc.corpus_id, {"skipped": "expansion_done_or_none"}
        if not apply:
            rows = pl.load_rows(doc, segment_dir)
            units = ru.review_units(src.read_source(doc), rows)
            selected = select_sampled(units, corpus_id=doc.corpus_id, cfg=cfg)
            return doc.corpus_id, {"dry_run": True, "units": len(units),
                                   "selected": len(selected)}
        try:
            item = review_one(doc, cfg=cfg, segment_dir=segment_dir, kinds=kinds,
                              complete=complete, workers=1)
            hc.seal_ledger(pl.ledger_paths(doc, segment_dir)["review_body"],
                           hc.baseline_pointer(pl.a11_path(doc, segment_dir)))
        except (ValueError, OSError, lg.LedgerError) as exc:
            return doc.corpus_id, {"status": "failed", "error": str(exc)}
        _record_telemetry(run_id, "review_body", item, doc=doc,
                          segment_dir=segment_dir, workers=workers)
        return doc.corpus_id, item

    if stage == "review_unknown":
        run_id = lc.run_id()

        def unknown_task(doc: src.LitSource) -> tuple[str, dict]:
            if skip_reviewed and _already_unknown(doc, segment_dir):
                return doc.corpus_id, {"skipped": "already_unknown"}
            try:
                item = _unknown_doc(doc, cfg=cfg, segment_dir=segment_dir, apply=apply,
                                    complete=complete, workers=1)
            except (ValueError, OSError, lg.LedgerError) as exc:
                return doc.corpus_id, {"status": "failed", "error": str(exc)}
            if apply and item.get("stats"):
                _record_telemetry(run_id, "review_unknown", item, doc=doc,
                                  segment_dir=segment_dir, workers=workers)
            return doc.corpus_id, item

        with ThreadPoolExecutor(max_workers=max(1, min(workers, len(docs) or 1))) as pool:
            unknowns = dict(pool.map(unknown_task, docs))
        return {"results": unknowns, "stage": stage, "run_id": run_id}

    if stage == "review_guard":
        run_id = lc.run_id()
        pending = [doc for doc in docs
                   if not (skip_reviewed and _already_guarded(doc, segment_dir))]
        guarded = {doc.corpus_id: {"skipped": "already_guarded"}
                   for doc in docs if doc not in pending}
        if not apply:
            from tools.chunk.qa import exit_gate as eg
            gate = eg.load_cfg()
            works = [{"corpus_id": doc.corpus_id, "layer": doc.layer,
                      "source": src.read_source(doc),
                      "rows": pl.load_rows(doc, segment_dir)} for doc in pending]
            samples = eg.plan_samples(works, seed=gate["seed"],
                                      l1_l4_per_group=gate["l1_l4_per_group"],
                                      l5_l6_per_group=gate["l5_l6_per_group"])
            for doc in pending:
                guarded[doc.corpus_id] = {
                    "dry_run": True,
                    "selected": sum(1 for item in samples
                                    if item["corpus_id"] == doc.corpus_id)}
            return {"results": guarded, "stage": stage, "run_id": run_id}
        try:
            detail = pl.book_guard(pending, segment_dir=segment_dir, complete=complete)
            for doc in pending:
                hc.seal_guard(pl.ledger_paths(doc, segment_dir)["review_guard"],
                              hc.final_pointer(pl.a11_path(doc, segment_dir)))
                stat = (detail.get("by_corpus") or {}).get(doc.corpus_id) or {}
                guarded[doc.corpus_id] = {
                    "produced": int(stat.get("rows", 0)),
                    "mismatched": int(stat.get("mismatched", 0)),
                }
        except (ValueError, OSError, lg.LedgerError) as exc:
            for doc in pending:
                guarded[doc.corpus_id] = {"status": "failed", "error": str(exc)}
        return {"results": guarded, "stage": stage, "run_id": run_id}

    # 文档级并发：每篇只写自己的台账文件（原子写、无共享状态），故可并行
    with ThreadPoolExecutor(max_workers=max(1, min(workers, len(docs) or 1))) as pool:
        results = dict(pool.map(review_task, docs))
    return {"results": results, "stage": stage, "run_id": run_id}


# ---------------------------------------------------------------- CLI


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="python -m tools.chunk.L5_6.review_body_L5_L6",
        description="②-2 L5/L6 body 审核：统一抽查 + 同类扩查（只写台账，不写 A11）")
    p.add_argument("--stage", default="review_body", choices=STAGES,
                   help="review_body（②-2 抽查+扩查）/ review_final（③ 只查 unsure）"
                        " / review_guard（⑤ 原文与 content_type 是否匹配）"
                        " / review_unknown（②-1 unknown 区间收敛）")
    p.add_argument("--kind", choices=KINDS, action="append",
                   help="whole_body（全 body 统一抽查）/ expansion（同类扩查）；缺省两条都跑")
    g = p.add_mutually_exclusive_group()
    g.add_argument("--corpus")
    g.add_argument("--group")
    g.add_argument("--new-only", action="store_true")
    g.add_argument("--changed-only", action="store_true")
    g.add_argument("--all", dest="all_docs", action="store_true")
    mode = p.add_mutually_exclusive_group()
    mode.add_argument("--dry-run", action="store_true", help="只打印抽样规模（默认）")
    mode.add_argument("--apply", action="store_true", help="调用模型并写台账")
    p.add_argument("--force", action="store_true", help="忽略 ready+unchanged")
    p.add_argument("--layer", choices=("L5", "L6"), action="append")
    p.add_argument("--workers", type=int, default=1)
    p.add_argument("--limit", type=int, help="只处理前 N 篇（小批验证）")
    p.add_argument("--skip-reviewed", action="store_true",
                   help="跳过同基线台账已存在的篇（分阶段续跑，避免重复计费）")
    p.add_argument("--skip-expanded", action="store_true",
                   help="扩查续跑：跳过无触发类型或已扩查过的篇")
    p.add_argument("--segment-dir", help="chunk/segment 目录（默认 chunk_config）")
    p.add_argument("--root", help="corpus/ingest 目录")
    p.add_argument("--manifest", help="A1 docs/MANIFEST.json")
    return p


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    seg_dir = Path(args.segment_dir) if args.segment_dir else cc.dir("segment")
    root = Path(seg_dir).parent
    try:
        scope = sc.resolve(corpus=args.corpus, group=args.group, new_only=args.new_only,
                           changed_only=args.changed_only, all_docs=args.all_docs,
                           ingest_root=Path(args.root) if args.root else None,
                           manifest_path=Path(args.manifest) if args.manifest else None,
                           chunk_root=root,
                           chunk_rows=store.read(store.default_path(root)),
                           force=args.force,
                           layers=tuple(args.layer or ("L5", "L6")))
    except sc.ScopeError as exc:
        print(f"[usage] {exc}", file=sys.stderr)
        return 2
    print(sc.format_plan(scope, limit=5))
    kinds = tuple(args.kind or KINDS)
    try:
        cfg = qa_cfg()
    except KeyError as exc:
        print(f"[usage] {exc}", file=sys.stderr)
        return 2
    result = run(scope, kinds=kinds, cfg=cfg, segment_dir=seg_dir,
                 apply=args.apply, workers=args.workers, limit=args.limit,
                 skip_reviewed=args.skip_reviewed, skip_expanded=args.skip_expanded,
                 stage=args.stage)
    if not args.apply:
        if args.stage == "review_unknown":
            unknowns = sum(int(v.get("unknown_rows", 0)) for v in result["results"].values())
            packs = sum(int(v.get("packets", 0)) for v in result["results"].values())
            docs = sum(1 for v in result["results"].values() if v.get("unknown_rows"))
            print(f"[dry-run] {docs} 篇 / unknown 行 {unknowns} / 窗口 {packs}")
            return sc.exit_code(scope)
        if args.stage == "review_guard":
            selected = sum(int(v.get("selected", 0)) for v in result["results"].values())
            docs = sum(1 for v in result["results"].values() if v.get("selected"))
            print(f"[dry-run] {docs} 篇 / 抽检 {selected} 块")
            return sc.exit_code(scope)
        if args.stage == "review_final":
            unsure = sum(int(v.get("unsure", 0)) for v in result["results"].values())
            docs = sum(1 for v in result["results"].values() if v.get("unsure"))
            print(f"[dry-run] {docs} 篇 / unsure {unsure} 条")
            return sc.exit_code(scope)
        total = sum(int(v["selected"]) for v in result["results"].values())
        docs = sum(1 for v in result["results"].values() if v.get("selected"))
        print(f"[dry-run] {docs} 篇 / 抽样 {total} 单元（kind={','.join(kinds)}）")
        return sc.exit_code(scope)
    failed = {cid: v for cid, v in result["results"].items() if v.get("status") == "failed"}
    produced = sum(int(v.get("produced", 0)) for v in result["results"].values())
    if args.stage == "review_unknown":
        packs = sum(int(v.get("packets", 0)) for v in result["results"].values())
        print(f"[unknown] 窗口 {packs} 个 / 新台账行 {produced}")
    if args.stage == "review_guard":
        mismatched = sum(int(v.get("mismatched", 0)) for v in result["results"].values())
        print(f"[guard] 抽检 {produced} 块 / 不匹配 {mismatched} 块")
    skipped = sum(1 for v in result["results"].values() if v.get("skipped"))
    print(f"[apply:{args.stage}] {len(result['results'])} 篇（跳过 {skipped}）"
          f" / 新台账行 {produced} / 失败 {len(failed)}")
    for cid, v in list(failed.items())[:5]:
        print(f"  failed {cid}: {v['error']}", file=sys.stderr)
    return 1 if failed else sc.exit_code(scope)


if __name__ == "__main__":
    raise SystemExit(main())
