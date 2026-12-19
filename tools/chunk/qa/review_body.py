#!/usr/bin/env python3
"""review_body.py — ②③④⑤ 统一入口（0012 §7.5）。

    --stage review_unknown   ②-1 unknown 区间分类
    --stage review_body      ②-2/3/4 正文重判（--kind shorttext|longtext|expansion）
    --stage review_final     ③ 终审（只接 unsure）
    --stage review_guard     ⑤ 原文与 content_type 是否匹配
    --stage apply            ④ 放回（unknown → body → final）

纪律：②③④ 只产台账（`{stem}.{stage}.jsonl`），只有 `apply` 写 A11；
`--dry-run` 只打印送审规模；`--reuse-ledger` 仅在 A11 指纹未变时复用 certain/probable。
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT))

from tools.chunk import config as cc  # noqa: E402
from tools.chunk import scope as chunk_scope  # noqa: E402
from tools.chunk.manifest import store  # noqa: E402
from tools.chunk.qa import apply as ap  # noqa: E402
from tools.chunk.qa import ledger as lg  # noqa: E402
from tools.chunk.qa import hashchain as hc
from tools.chunk.qa import lifecycle as lc  # noqa: E402
from tools.chunk.qa import pipeline as pl  # noqa: E402
from tools.chunk.qa import review_units as ru  # noqa: E402
from tools.chunk.qa import telemetry  # noqa: E402
from tools.chunk.segment.source import read_source  # noqa: E402
from tools.corpus.log import get_logger, setup_logging  # noqa: E402

log = get_logger(__name__)

STAGES = ("review_unknown", "review_body", "review_final", "review_guard", "apply")


def packets_for(doc, stage: str, *, cfg: dict, segment_dir: Path,
                kind: str | None = None) -> list[dict]:
    """按阶段构造送审包（不调模型、不写盘）。"""
    rows = pl.load_rows(doc, segment_dir)
    lines = read_source(doc)
    sha = hc.baseline_pointer(pl.a11_path(doc, segment_dir))
    common = dict(corpus_id=doc.corpus_id, group=doc.group, source_path=doc.rel_path,
                  input_sha256=doc.sha256, baseline_sha256=sha)
    if stage == "review_unknown":
        return ru.build_unknown_packets(lines=lines, rows=rows, cfg=cfg, **common)
    if stage == "review_body":
        units = ru.review_units(lines, rows)
        selected = []
        if kind in (None, "shorttext"):
            selected += ru.select_shorttext(units, cfg=cfg)
        if kind in (None, "longtext"):
            selected += ru.select_longtext(units, lines=lines, cfg=cfg)
        if kind == "expansion":
            ledgers = pl.load_ledgers(doc, segment_dir)
            triggers = ru.expansion_triggers(ledgers["review_body"], cfg=cfg)
            positive = next((r for r in ledgers["review_body"]
                             if r.get("final_content_type") in triggers), None)
            return ru.plan_expansion_packets(
                lines=lines, rows=rows, cfg=cfg, targets=triggers,
                reviewed={(int(r["line_start"]), int(r["line_end"]))
                          for r in ledgers["review_body"]},
                positive_sample=positive, **common) if triggers else []
        return ru.plan_review_packets(
            lines=lines, rows=rows, units=selected,
            sample_kind="longtext" if kind == "longtext" else "shorttext",
            cfg=cfg, **common)
    if stage == "review_final":
        ledgers = pl.load_ledgers(doc, segment_dir)
        unsure = ru.select_unsure(ledgers)
        return ru.plan_final_packets(lines=lines, rows=rows, units=unsure, cfg=cfg, **common)
    if stage == "review_guard":
        ledgers = pl.load_ledgers(doc, segment_dir)
        reclassified = [(int(r["line_start"]), int(r["line_end"]))
                        for stage_name in ("review_unknown", "review_body")
                        for r in ledgers[stage_name]]
        return ru.plan_guard_packets(lines=lines, rows=rows, cfg=cfg,
                                     reclassified=reclassified, **common)
    raise ValueError(f"未知阶段: {stage}")


def run_stage(scope, stage: str, *, cfg: dict, segment_dir: Path, chunk_root: Path,
              kind: str | None = None, reuse: bool = False,
              run_id: str | None = None, from_step: str = "apply",
              complete=None, workers: int = 1) -> dict:
    """按范围执行一个阶段；②③④ 写台账，`apply` 写 A11。"""
    results: dict[str, dict] = {}
    run_id = run_id or telemetry.current_run_id()
    if stage == "apply":
        outcome = pl.run_scope(scope, cfg=cfg, segment_dir=segment_dir,
                               chunk_root=chunk_root, steps=("apply",),
                               run=run_id, from_step=from_step, workers=workers)
        return outcome
    if from_step in {"parse", "review", "final", "guard"} and stage == "review_body":
        run = run_id or lc.run_id()
        for doc in scope.to_process:
            files = [pl.a11_path(doc, segment_dir), *pl.ledger_paths(doc, segment_dir).values()]
            if any(path.exists() for path in files):
                lc.archive_corpus(chunk_root, run, doc.corpus_id, files)
        lc.prune_archives(chunk_root, int(cc.run_section().get("archive_keep", 3)))

    if stage == "review_guard":
        try:
            detail = pl.book_guard(list(scope.to_process), segment_dir=segment_dir,
                                   complete=complete)
            for doc in scope.to_process:
                hc.seal_guard(pl.ledger_paths(doc, segment_dir)["review_guard"],
                              hc.final_pointer(pl.a11_path(doc, segment_dir)))
                results[doc.corpus_id] = {"status": "pending", **detail}
        except (ValueError, OSError) as exc:
            for doc in scope.to_process:
                results[doc.corpus_id] = {"status": "failed", "error": str(exc)}
            log.error(f"[review_guard] {exc}")
        return {"results": results}

    for doc in scope.to_process:
        try:
            baseline = hc.baseline_pointer(pl.a11_path(doc, segment_dir))
            paths = pl.ledger_paths(doc, segment_dir)
            if stage == "review_unknown":
                detail = pl.review_unknown_one(doc, cfg=cfg, segment_dir=segment_dir,
                                               baseline_sha256=baseline, complete=complete,
                                               reuse=reuse, workers=workers)
                hc.seal_ledger(paths["review_unknown"], baseline)
            elif stage == "review_body":
                detail = pl.review_one(doc, cfg=cfg, segment_dir=segment_dir,
                                       baseline_sha256=baseline, complete=complete,
                                       kinds=_kinds(kind), workers=workers)
                hc.seal_ledger(paths["review_body"], baseline)
            elif stage == "review_final":
                for name in ("review_unknown", "review_body"):
                    hc.ensure_file(paths[name])
                detail = pl.final_one(doc, cfg=cfg, segment_dir=segment_dir,
                                      baseline_sha256=baseline, complete=complete,
                                      workers=workers)
                hc.seal_final_ledger(paths, baseline)
            else:
                raise ValueError(f"未知阶段: {stage}")
            results[doc.corpus_id] = {"status": "pending", **detail}
        except (ValueError, OSError) as exc:
            results[doc.corpus_id] = {"status": "failed", "error": str(exc)}
            log.error(f"[{stage}] {doc.corpus_id}: {exc}")
        else:
            _record_stats(run_id, stage, kind, doc, results[doc.corpus_id], workers)
    return {"results": results}


def _record_stats(run_id: str, stage: str, kind: str | None, doc, item: dict,
                  workers: int) -> None:
    """把本阶段的调用计数/耗时写入 `chunk/.llm_stats.jsonl`（供 qa 的 cost 段）。"""
    stats = item.get("stats") or {}
    chunk_root = Path(cc.dir("segment")).parent
    if stage == "review_body" and stats and all(isinstance(v, dict) for v in stats.values()):
        for sample_kind, value in stats.items():
            telemetry.record(run_id=run_id, stage=stage, kind=sample_kind,
                             corpus_id=doc.corpus_id, stats=value,
                             workers=workers, chunk_root=chunk_root)
        return
    if isinstance(stats, dict) and stats:
        telemetry.record(run_id=run_id, stage=stage,
                         kind=kind if stage == "review_body" else None,
                         corpus_id=doc.corpus_id, stats=stats,
                         workers=workers, chunk_root=chunk_root)


def _kinds(kind: str | None) -> tuple[str, ...]:
    """`--kind` → 送审路数；缺省跑全三路。"""
    return (kind,) if kind else pl.REVIEW_KINDS


def verify(scope, *, segment_dir: Path) -> dict:
    """只读校验：四张台账是否齐备且哈希自洽；A11 是否已按台账放回。"""
    problems: dict[str, list[str]] = {}
    for doc in scope.to_process:
        issues: list[str] = []
        ledgers = pl.load_ledgers(doc, segment_dir)
        for stage, rows in ledgers.items():
            try:
                lg.validate_ledger(rows)
            except lg.LedgerError as exc:
                issues.append(f"{stage}: {exc}")
        path = pl.a11_path(doc, segment_dir)
        if not path.exists():
            issues.append("缺 A11")
        else:
            try:
                baseline = hc.baseline_pointer(path)
                verdict = ap.apply_corpus(
                    pl.load_rows(doc, segment_dir), ledgers,
                    baseline_sha256=baseline, corpus_id=doc.corpus_id,
                    line_count=doc.line_count,
                    risk_max=float(cc.value("body_review", "body_reclassify_max")))
                if verdict["changed"]:
                    issues.append("台账尚未完全放回")
            except (ap.ApplyError, hc.HashChainError) as exc:
                issues.append(str(exc))
        if issues:
            problems[doc.corpus_id] = issues
    return {"problems": problems, "ok": not problems}


def main() -> int:
    ap_ = argparse.ArgumentParser(description="chunk 审核统一入口（②③④⑤）")
    ap_.add_argument("--stage", choices=STAGES)
    ap_.add_argument("--kind", choices=("shorttext", "longtext", "expansion"))
    group = ap_.add_mutually_exclusive_group()
    group.add_argument("--corpus")
    group.add_argument("--group")
    group.add_argument("--new-only", action="store_true")
    group.add_argument("--changed-only", action="store_true")
    group.add_argument("--all", action="store_true")
    modes = ap_.add_mutually_exclusive_group()
    modes.add_argument("--dry-run", action="store_true", help="只打印送审规模（默认）")
    modes.add_argument("--apply", action="store_true", help="执行并写台账/A11")
    modes.add_argument("--verify", action="store_true", help="只读校验台账与 A11")
    ap_.add_argument("--from", dest="from_step", default="apply",
                     choices=("parse", "review", "final", "guard", "apply"),
                     help="仅 --stage review_body 且值为 parse/review/final/guard 时复制归档。正常流程不传")
    ap_.add_argument("--reuse-ledger", action="store_true",
                     help="A11 指纹未变时复用 certain/probable 结论")
    ap_.add_argument("--force", action="store_true", help="忽略 --skip-ready")
    ap_.add_argument("--backfill-upstream", action="store_true",
                     help="纯数据订正：为既有 review_final 台账补上游行哈希（不调模型）")
    ap_.add_argument("--workers", type=int, default=1,
                     help="并发线程数（默认 1=串行；8-16 可显著缩短墙钟）")
    ap_.add_argument("--run-id")
    ap_.add_argument("--human-final-decision", action="store_true",
                     help="按最新 qa_need_human_<戳>.jsonl 写回 A11（不读治理前档案）")
    a = ap_.parse_args()
    if a.human_final_decision:
        from tools.chunk.qa import exit_gate as eg
        chunk_root = cc.chunk_root()
        return eg.apply_human_final_decision(
            manifest_path=store.default_path(chunk_root),
            chunk_root=chunk_root)
    if not a.stage and not a.backfill_upstream:
        ap_.error("--stage 必填（仅 --backfill-upstream 模式可省略）")

    segment_dir = cc.dir("segment")
    chunk_root = Path(segment_dir).parent
    try:
        scope = chunk_scope.resolve(
            corpus=a.corpus, group=a.group, new_only=a.new_only,
            changed_only=a.changed_only, all_docs=a.all,
            chunk_rows=store.read(store.default_path(chunk_root)),
            skip_ready=not a.force and a.stage != "apply", force=a.force)
    except chunk_scope.ScopeError as exc:
        ap_.error(str(exc))
    print(chunk_scope.format_plan(scope))

    if a.backfill_upstream:
        if not a.apply:
            log.info("[backfill] 需与 --apply 同用（只读模式请直接退出）")
            return 0
        summary = pl.backfill_upstream(scope, segment_dir=segment_dir,
                                       chunk_root=chunk_root)
        log.info(f"[backfill] {summary['corpora']} 篇 / 台账行 {summary['rows_fixed']} / "
                 f"A11 provenance {summary['provenance_fixed']}")
        return 0

    if a.verify:
        result = verify(scope, segment_dir=segment_dir)
        for cid, issues in result["problems"].items():
            for issue in issues:
                log.error(f"[verify] {cid}: {issue}")
        return 0 if result["ok"] else 1

    if not a.apply:
        total = 0
        for doc in scope.to_process:
            count = len(packets_for(doc, a.stage, cfg=_cfg(a.stage, segment_dir),
                                    segment_dir=segment_dir, kind=a.kind))
            total += count
            log.info(f"[{a.stage}] {doc.corpus_id}: {count} 包")
        log.info(f"[{a.stage}] 合计 {total} 包（dry-run）")
        return 0

    try:
        result = run_stage(scope, a.stage, cfg=_cfg(a.stage, segment_dir),
                           segment_dir=segment_dir, chunk_root=chunk_root,
                           kind=a.kind, reuse=a.reuse_ledger, run_id=a.run_id,
                           from_step=a.from_step, workers=max(1, a.workers))
    except (ValueError, OSError) as exc:
        log.error(f"[fail] {exc}")
        return 1
    failed = [cid for cid, item in result.get("results", {}).items()
              if item.get("status") == "failed"]
    for cid in failed:
        log.error(f"[{a.stage}] {cid} 失败")
    return 1 if failed else 0


def _cfg(stage: str = "review_body", segment_dir: Path | None = None) -> dict:
    """②③④⑤ 共用 `body_review` 段（阶段差异由 stage 分支处理，不复用多套键）。"""
    return dict(cc.load()["body_review"])


if __name__ == "__main__":
    setup_logging()
    sys.exit(main())
