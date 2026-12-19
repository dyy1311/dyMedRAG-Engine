#!/usr/bin/env python3
"""qa_chunk.py — chunk 门禁与两份报告（0012 FR-17/FR-18）。

产出（且只产这两份）：
    chunk/reports/qa_{run_id}.json          Q11/Q12/Q14/Q16 + 扩查/双向门/误伤/成本
    chunk/reports/integrity_{run_id}.json   H-1~H-4 + 三哈希 + 台账链 + 行数守恒

Q15（依赖人工复审）废止；Q16 不再独立成文件，A/B 口径并入 qa 报告。
退出码：0 通过 / 1 发现项 / 2 用法错误。
"""
from __future__ import annotations

import argparse
import json
import sys
from datetime import datetime
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT))

from tools.chunk import config as cc  # noqa: E402
from tools.chunk import scope as chunk_scope  # noqa: E402
from tools.chunk.manifest import store  # noqa: E402
from tools.chunk.qa import apply as ap  # noqa: E402
from tools.chunk.qa import exit_gate as eg  # noqa: E402
from tools.chunk.qa import hashchain as hc  # noqa: E402
from tools.chunk.qa import pipeline as pl  # noqa: E402
from tools.chunk.qa import review_units as ru  # noqa: E402
from tools.chunk.qa import reports as rp  # noqa: E402
from tools.chunk.qa import telemetry  # noqa: E402
from tools.chunk.segment.source import read_source  # noqa: E402
from tools.corpus.log import get_logger, setup_logging  # noqa: E402

log = get_logger(__name__)


def collect_works(scope, *, segment_dir: Path, chunk_root: Path) -> list[dict[str, Any]]:
    """把本次范围内的 A11 / 台账 / ingest 读进内存，并**从台账推导**报告各段。

    qa 常作为 ⑤ 之后的独立步骤运行，拿不到 ②③④ 的内存结果；
    final / body_guard / expansion / 风险门必须由台账重算，否则报告全零。
    """
    cfg = dict(cc.load()["body_review"])
    manifest = {r["corpus_id"]: r for r in store.read(store.default_path(chunk_root))}
    works: list[dict[str, Any]] = []
    for doc in scope.to_process:
        path = pl.a11_path(doc, segment_dir)
        if not path.exists():
            raise ValueError(f"{doc.corpus_id} 缺少 A11，请先完成分块")
        rows = ap.read_rows(path)
        lines = read_source(doc)
        ledgers = pl.load_ledgers(doc, segment_dir)
        decisions, final_stats = ap.synthesize_final(ledgers, ledgers["review_final"])
        reclassified = [(int(row["line_start"]), int(row["line_end"]))
                        for stage in ("review_unknown", "review_body")
                        for row in ledgers[stage]]
        _, counts = ru.guard_plan(rows, cfg=cfg, reclassified=reclassified)
        guard = rp.guard_section(ledgers["review_guard"],
                                 harm_max=float(cfg.get("guard_harm_max", 0.05)))
        guard["no_body_no_type"] = ap.guard_missing_types(counts)
        reviewed = {(int(row["line_start"]), int(row["line_end"]))
                    for stage in ("review_unknown", "review_body", "review_final")
                    for row in ledgers[stage]}
        short_limit = int(cfg.get("shorttext_max_chars", 1000))
        remaining = sum(
            1 for unit in ru.review_units(lines, rows)
            if unit.span not in reviewed
            and len("\n".join(lines[unit.line_start - 1:unit.line_end])) <= short_limit)
        expansion = rp.expansion_section(ledgers["review_body"],
                                         targets=cfg["expansion_targets"],
                                         remaining_units=remaining)
        overrides = cfg.get("body_reclassify_max_overrides") or {}
        gate = rp.risk_gate_section(
            decisions, line_count=doc.line_count,
            limit=float(overrides.get(doc.corpus_id, cfg["body_reclassify_max"])))
        entry = manifest.get(doc.corpus_id, {})
        guard_file = pl.ledger_paths(doc, segment_dir)["review_guard"]
        final_hash = store.sha256_file(path)
        works.append({
            "corpus_id": doc.corpus_id, "group": doc.group, "layer": doc.layer,
            "source_path": doc.rel_path,
            "source": lines, "line_count": doc.line_count,
            "rows": rows, "ledgers": ledgers,
            "input_sha256": doc.sha256,
            "blocks_sha256": _baseline(path),
            "a11_sha256": final_hash,
            "guard_anchor_ok": eg.guard_anchor_ok(entry, doc.corpus_id, doc.sha256, final_hash, guard_file),
            "final": rp.final_section(final_stats, rows=rows),
            "body_guard": guard,
            "expansion": expansion,
            "apply": {"ratio": gate["body_reclassify_ratio"],
                      "blocked_reason": None},
        })
    return works


def _baseline(path: Path) -> str | None:
    try:
        return hc.baseline_pointer(path)
    except hc.HashChainError:
        return None


def report_paths(chunk_root: Path, run_id: str) -> tuple[Path, Path]:
    """两份报告路径（固定扁平布局，不再有子目录）。"""
    base = Path(chunk_root) / "reports"
    return base / f"qa_{run_id}.json", base / f"integrity_{run_id}.json"


def run(scope, *, segment_dir: Path, chunk_root: Path, run_id: str | None = None,
        thresholds: dict[str, float] | None = None,
        results: dict[str, Any] | None = None,
        cost: dict[str, Any] | None = None,
        exit_review: Path | None = None, judge=None) -> dict[str, Any]:
    """生成两份报告并落盘；返回 `{qa, integrity, ok}`。"""
    run_id = run_id or telemetry.current_run_id(chunk_root)
    manifest_rows = store.read(store.default_path(chunk_root))
    works = collect_works(scope, segment_dir=segment_dir, chunk_root=chunk_root)

    # run 段只保留本次处理的 corpus 结论；batch 段从 manifest 汇总（不重算）
    for work in works:
        # 放回和初审可用内存结果。book_guard 只返回执行计数，Q16 始终按原账计算。
        outcome = ((results or {}).get("results") or {}).get(work["corpus_id"]) or {}
        detail = outcome.get("detail") or {}
        if detail.get("apply") is not None:
            work["apply"] = detail["apply"]
        if detail.get("review") is not None:
            work["review"] = detail["review"]
    manifest_by_id = {str(row["corpus_id"]): row for row in manifest_rows}
    stale = [work["corpus_id"] for work in works
             if str((manifest_by_id.get(work["corpus_id"]) or {}).get("input_sha256"))
             != str(work["input_sha256"])]
    batch = pl.batch_summary(manifest_rows, run_id=run_id, changed=stale)
    th = thresholds or {
        "repeat_n": int(cc.value("segment", "repeat_n")),
        "q11_noise_max": float(cc.value("qa", "q11_noise_max")),
        "q11_repeat_max": float(cc.value("qa", "q11_repeat_max")),
        "q11_page_number_max": float(cc.value("qa", "q11_page_number_max")),
        "q16_mislabel_max": float(cc.value("qa", "q16_mislabel_max")),
        "q16_offtopic_max": float(cc.value("qa", "q16_offtopic_max")),
        "q16_offtopic_hard_max": float(cc.value("qa", "q16_offtopic_hard_max")),
        "still_unknown_gate": bool(cc.value("qa", "still_unknown_gate")),
    }
    measured = cost or telemetry.cost_section(
        telemetry.read(run_id=run_id, chunk_root=chunk_root))
    gate = eg.load_cfg()
    exit_result = eg.check_exits(works, gate, exit_review)
    nh_table = eg.sync_need_human_table(
        chunk_root, eg.records_from_works(works, run_id=run_id),
        run_id=run_id, works=works,
        scope={**scope.to_dict(), "pipeline": "L1_L4"})
    qa = rp.build_qa_report(works=works, scope=scope.to_dict(), run_id=run_id,
                            thresholds=th, batch=batch, cost=measured,
                            exit_result=exit_result)
    eg.attach_table_to_qa(qa, nh_table)
    qa["generated_at"] = datetime.now().isoformat(timespec="seconds")
    integrity = rp.build_integrity_report(works=works, manifest_rows=manifest_rows,
                                          scope=scope.to_dict(), run_id=run_id)
    integrity["generated_at"] = qa["generated_at"]

    qa_path, integrity_path = report_paths(chunk_root, run_id)
    qa_path.parent.mkdir(parents=True, exist_ok=True)
    qa_path.write_text(json.dumps(qa, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    integrity_path.write_text(json.dumps(integrity, ensure_ascii=False, indent=1) + "\n",
                              encoding="utf-8")

    exit_max = float(cc.value("qa", "exit_l1_l4_max"))
    verdicts: dict[str, bool] = {}
    for work in works:
        cid = str(work["corpus_id"])
        metrics = rp.q11_metrics(work["source"], work["rows"], repeat_n=int(th["repeat_n"]))
        # 契约字段是 page_rate（字段契约 q11）；阈值键才叫 q11_page_number_max
        q11_passed = (metrics["noise_rate"] <= th["q11_noise_max"]
                      and metrics["repeat_rate"] <= th["q11_repeat_max"]
                      and metrics["page_rate"] <= th["q11_page_number_max"])
        q14_passed = bool(rp.q14_metrics(work["source"], work["rows"])["passed"])
        verdicts[cid] = rp.corpus_qa_ok(
            work, manifest_row=manifest_by_id.get(cid),
            q11_passed=q11_passed, q14_passed=q14_passed, exit_max=exit_max)
    ok = all(verdicts.values()) if verdicts else True
    ready_n = sum(1 for passed in verdicts.values() if passed)
    missing = [cid for cid in verdicts if cid not in manifest_by_id]
    for cid in missing:
        log.error(f"[qa] {cid} 总账没有这一篇，不写状态")
    writable = {cid: passed for cid, passed in verdicts.items() if cid in manifest_by_id}
    if writable:
        pl.write_qa_status(chunk_root, writable)
    log.info(f"[qa] {len(works)} 篇 → {qa_path.name} / {integrity_path.name}"
             f"（{'PASS' if ok else 'FAIL'} / 按篇 ready {ready_n} failed {len(verdicts) - ready_n}）")
    return {"qa": qa_path, "integrity": integrity_path, "ok": ok,
            "report": qa, "integrity_report": integrity}


def _scope_from_args(a, chunk_root: Path):
    return chunk_scope.resolve(
        corpus=a.corpus, group=a.group, new_only=a.new_only,
        changed_only=a.changed_only, all_docs=a.all,
        chunk_rows=store.read(store.default_path(chunk_root)),
        skip_ready=not a.force, force=a.force)


def main() -> int:
    ap_ = argparse.ArgumentParser(
        description="chunk 门禁与两份报告（Q11/Q12/Q14/Q16）。--apply 按篇写 chunk_status / blocked_reason")
    group = ap_.add_mutually_exclusive_group()
    group.add_argument("--corpus")
    group.add_argument("--group")
    group.add_argument("--new-only", action="store_true")
    group.add_argument("--changed-only", action="store_true")
    group.add_argument("--all", action="store_true")
    ap_.add_argument("--run-id")
    ap_.add_argument("--exit-review", type=Path, help="本地逐篇出门分歧复核 JSONL，默认只预演")
    ap_.add_argument("--force", action="store_true", help="忽略 --skip-ready")
    mode = ap_.add_mutually_exclusive_group()
    mode.add_argument("--exit-summary", action="store_true", help="只读核对出门账，末行打印分层 JSON")
    mode.add_argument("--dry-run", action="store_true", help="只出计划，指定出门复核时预验")
    mode.add_argument("--apply", action="store_true",
                      help="写两份报告，并按篇写 chunk_status / blocked_reason")
    a = ap_.parse_args()
    chunk_root = cc.chunk_root()
    try:
        scope = _scope_from_args(a, chunk_root)
    except chunk_scope.ScopeError as exc:
        ap_.error(str(exc))
    print(chunk_scope.format_plan(scope))
    try:
        if not a.apply:
            if a.exit_review is None and not a.exit_summary:
                return 0
            works = eg.collect_exit_works(scope.to_process, cc.dir("segment"), chunk_root)
            summary = eg.check_exits(works, eg.load_cfg(), a.exit_review)
            if a.exit_summary:
                print(json.dumps(summary, ensure_ascii=False))
                return 0 if summary["passed"] else 1
            for work in works:
                decision = work["exit"]
                print(work["corpus_id"], decision["status"], len(decision["disputes"]))
            return 0 if summary["passed"] else 1
        result = run(scope, segment_dir=cc.dir("segment"), chunk_root=chunk_root,
                     run_id=a.run_id, exit_review=a.exit_review)
    except (ValueError, OSError) as exc:
        log.error(f"[fail] {exc}")
        return 1
    return 0 if result["ok"] else 1


if __name__ == "__main__":
    setup_logging()
    sys.exit(main())
