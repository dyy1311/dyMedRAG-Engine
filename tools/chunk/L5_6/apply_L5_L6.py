#!/usr/bin/env python3
"""apply_L5_L6.py — ④ 放回：台账 → A11（写 note/provenance）+ 风险门 + 归档。

与 0012 同构（不改冻结实现）：
  - 复用 `qa.apply.apply_corpus`（合成终审 → 固定顺序放回 → 风险门 → 幂等）；
  - 复用 `segment.detect_blocks.write_sidecar`（原子写）；
  - 复用 `qa.lifecycle.archive_corpus/prune_archives`（覆盖前归档）；
  - 本模块只写 A11；A13 记账由 `ledger_L5_L6` 负责（`--ledger` 时调用）。

口径：
  - `R_full_type_reclassify` = 任意初始类型→非 body 的行数 ÷ ingest 行数（门禁，阈值 `l5_6.qa.body_reclassify_max`）；
  - `R_body_reclassify_ratio` = **仅 body→非 body** 的行数 ÷ 放回前 A11 的 body 行数（观测，不阻断）。

退出码：0 通过 / 1 有阻断或失败 / 2 用法错误。
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

from tools.chunk import config as cc
from tools.chunk.L5_6 import scope_L5_L6 as sc
from tools.chunk.L5_6 import source_L5_L6 as src
from tools.chunk.manifest import store
from tools.chunk.qa import apply as ap
from tools.chunk.qa import hashchain as hc
from tools.chunk.qa import ledger as lg
from tools.chunk.qa import lifecycle as lc
from tools.chunk.qa import pipeline as pl
from tools.chunk.segment import detect_blocks as dc

UNKNOWN = "unknown_need_review"
NEED_HUMAN = "need_human"      # F63：终审未决的终态（人工裁决，不回 ②-1）


def _span(decision: dict) -> int:
    return int(decision["line_end"]) - int(decision["line_start"]) + 1


def reclassify_ratios(rows: list[dict], ledgers: dict[str, list[dict]],
                      line_count: int) -> dict:
    """计算两个改判比例（口径见模块 docstring，分子不同）。"""
    decisions, final_stats = ap.synthesize_final(ledgers, ledgers.get("review_final") or [])
    body_lines = sum(_span(r) for r in rows if r.get("content_type") == "body")
    changed = [d for d in decisions if d.get("final_content_type") not in (None, "body")]
    all_recl = sum(_span(d) for d in changed)
    body_recl = sum(_span(d) for d in changed
                    if str(d.get("initial_content_type")) == "body")
    return {
        "R_full_type_reclassify": (all_recl / line_count) if line_count else 0.0,
        "R_body_reclassify_ratio": (body_recl / body_lines) if body_lines else 0.0,
        "reclassified_lines": all_recl,
        "body_reclassified_lines": body_recl,
        "body_lines": body_lines,
        "still_unknown_spans": [[int(d["line_start"]), int(d["line_end"])]
                                for d in decisions if d.get("final_content_type") == NEED_HUMAN],
        "final": final_stats,
    }


def apply_one(doc: src.LitSource, *, cfg: dict, segment_dir: Path, chunk_root: Path,
              run_id: str, ledger: bool = False) -> dict:
    """单篇放回：算 → （改动时）归档 → 原子写 A11；失败不触碰目标文件。"""
    rows = pl.load_rows(doc, segment_dir)
    path = pl.a11_path(doc, segment_dir)
    baseline = hc.baseline_pointer(path)
    ledgers = pl.load_ledgers(doc, segment_dir)
    ratios = reclassify_ratios(rows, ledgers, doc.line_count)
    result = ap.apply_corpus(rows, ledgers, baseline_sha256=baseline,
                             corpus_id=doc.corpus_id, line_count=doc.line_count,
                             risk_max=float(cfg["body_reclassify_max"]))
    archived: list[str] = []
    if result["changed"] and result["blocked_reason"] is None:
        if path.exists():
            # 只归档、不 prune：归档回收交给 cleanup（大批量删除会触发环境安全守卫）
            archived = lc.archive_corpus(Path(chunk_root), run_id, doc.corpus_id, [path])
        dc.write_sidecar(path, result["rows"])
    if not str(hc.latest_version(path).get("final_sha256") or ""):
        hc.seal_a11(path, chunk_root=chunk_root)
    return {"corpus_id": doc.corpus_id, "changed": bool(result["changed"]),
            "blocked_reason": result["blocked_reason"],
            "ratio": result["ratio"], "archived": archived, "ledger": False,
            **ratios}


def ensure_ledgers(docs: list[src.LitSource], *, segment_dir: Path) -> int:
    """补齐空 `review_unknown` 台账（该篇 ②-1 无待审区间 → 0 行）。

    A13 H-3 要求「四张台账哈希自洽」，而 `store.ledger_refs` 只登记已存在的文件；
    未触发 ②-1 的篇若缺文件，A13 只有 3 条引用 → `update_chunk_manifest --verify` 报错。
    空台账＝「该 stage 已执行且无待审行」，与 L1/L4 的四台账口径一致。
    """
    created = 0
    for doc in docs:
        for path in pl.ledger_paths(doc, segment_dir).values():
            if path.exists():
                continue
            lg.write_ledger(path, [])
            created += 1
    return created


def commit_ledger(results: dict[str, dict], *, scope: sc.LitScope,
                  segment_dir: Path, chunk_root: Path, run_id: str) -> dict:
    """终轮记账：只为本次实际放回的篇生成 A13 行并受控写入（A1/A2/A3）。"""
    from tools.chunk.L5_6 import ledger_L5_L6 as ll

    docs = [d for d in scope.to_process if d.corpus_id in results]
    ensure_ledgers(docs, segment_dir=segment_dir)
    previous = {str(row["corpus_id"]): row
                for row in store.read(store.default_path(chunk_root))}
    rows = []
    for doc in docs:
        a11 = pl.a11_path(doc, segment_dir)
        paths = pl.ledger_paths(doc, segment_dir)
        version = hc.latest_version(a11)
        hashes = {
            "blocks_sha256": version.get("baseline_sha256"),
            "a11_sha256": str(version.get("final_sha256") or "") or None,
            "ledgers": hc.file_refs(doc.corpus_id, paths, chunk_root=chunk_root),
        }
        rows.append(pl.build_manifest_row(
            doc, segment_dir=segment_dir, chunk_root=chunk_root, status="pending",
            hashes=hashes, previous=previous.get(doc.corpus_id)))
    ids = {d.corpus_id for d in docs}
    return ll.commit(rows, chunk_root=chunk_root, run_id=run_id, scope_ids=ids)


def _doc_report(corpus_id: str, value: dict) -> dict:
    return {
        "corpus_id": corpus_id,
        "changed": bool(value.get("changed")),
        "blocked_reason": value.get("blocked_reason"),
        "status": value.get("status", "ok"),
        "error": value.get("error"),
        "ratio": value.get("ratio"),
        "R_full_type_reclassify": value.get("R_full_type_reclassify"),
        "R_body_reclassify_ratio": value.get("R_body_reclassify_ratio"),
        "reclassified_lines": value.get("reclassified_lines"),
        "body_reclassified_lines": value.get("body_reclassified_lines"),
        "body_lines": value.get("body_lines"),
        "still_unknown_spans": value.get("still_unknown_spans") or [],
        "final": value.get("final"),
    }


def write_report(out: dict, *, chunk_root: Path, ledger_out: dict | None = None) -> Path:
    """写 `chunk/reports/l56_apply_{run_id}.json`（分布 + 阻断清单 + unknown 行号）。"""
    import json

    results = out["results"]
    docs = [_doc_report(cid, v) for cid, v in sorted(results.items())]
    full = sorted(d["R_full_type_reclassify"] or 0.0 for d in docs)
    body = sorted(d["R_body_reclassify_ratio"] or 0.0 for d in docs)

    def pct(values: list[float], q: float) -> float:
        return round(values[min(len(values) - 1, int(len(values) * q))], 4) if values else 0.0

    unknown = [{"corpus_id": d["corpus_id"], "spans": d["still_unknown_spans"]}
               for d in docs if d["still_unknown_spans"]]
    if ledger_out:
        ledger_out = {**ledger_out, "backup_dir": str(ledger_out["backup_dir"])}
    payload = {
        "run_id": out["run_id"],
        "applied": out["applied"],
        "pages": len(docs),
        "changed": sum(1 for d in docs if d["changed"]),
        "blocked": [{"corpus_id": d["corpus_id"], "reason": d["blocked_reason"],
                     "ratio": d["ratio"]} for d in docs if d["blocked_reason"]],
        "failed": [{"corpus_id": d["corpus_id"], "error": d["error"]}
                   for d in docs if d["status"] == "failed"],
        "R_full_type_reclassify": {"p50": pct(full, 0.5), "max": pct(full, 1.0),
                                   "mean": round(sum(full) / len(full), 4) if full else 0.0},
        "R_body_reclassify_ratio": {"p50": pct(body, 0.5), "max": pct(body, 1.0),
                                    "mean": round(sum(body) / len(body), 4) if body else 0.0},
        "unknown_pages": len(unknown),
        "unknown_rows": sum(len(u["spans"]) for u in unknown),
        "unknown": unknown,
        "ledger": ledger_out,
        "docs": docs,
    }
    reports = Path(chunk_root) / "reports"
    reports.mkdir(parents=True, exist_ok=True)
    path = reports / f"l56_apply_{out['run_id']}.json"
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return path


def run(scope: sc.LitScope, *, cfg: dict, segment_dir: Path, chunk_root: Path,
        apply: bool = False, ledger: bool = False, workers: int = 1,
        limit: int | None = None) -> dict:
    """按范围放回；`apply=False` 只报比例与阻断（不写盘）。"""
    from concurrent.futures import ThreadPoolExecutor

    run_id = lc.run_id()
    docs = scope.to_process[:limit] if limit else scope.to_process

    def task(doc: src.LitSource) -> tuple[str, dict]:
        if not apply:
            rows = pl.load_rows(doc, segment_dir)
            ledgers = pl.load_ledgers(doc, segment_dir)
            ratios = reclassify_ratios(rows, ledgers, doc.line_count)
            baseline = hc.baseline_pointer(pl.a11_path(doc, segment_dir))
            res = ap.apply_corpus(
                rows, ledgers, baseline_sha256=baseline, corpus_id=doc.corpus_id,
                line_count=doc.line_count, risk_max=float(cfg["body_reclassify_max"]))
            return doc.corpus_id, {"dry_run": True, "ratio": res["ratio"],
                                   "blocked_reason": res["blocked_reason"], **ratios}
        try:
            return doc.corpus_id, apply_one(doc, cfg=cfg, segment_dir=segment_dir,
                                            chunk_root=chunk_root, run_id=run_id,
                                            ledger=ledger)
        except (ValueError, OSError, lg.LedgerError) as exc:
            return doc.corpus_id, {"status": "failed", "error": str(exc)}

    with ThreadPoolExecutor(max_workers=max(1, min(workers, len(docs) or 1))) as pool:
        results = dict(pool.map(task, docs))
    return {"results": results, "run_id": run_id, "applied": apply}


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="python -m tools.chunk.L5_6.apply_L5_L6",
        description="④ 放回：台账 → A11（note/provenance）+ 风险门 + 归档")
    g = p.add_mutually_exclusive_group()
    g.add_argument("--corpus", help="单个 corpus_id")
    g.add_argument("--group", help="文献组")
    g.add_argument("--new-only", action="store_true")
    g.add_argument("--changed-only", action="store_true")
    g.add_argument("--all", dest="all_docs", action="store_true")
    mode = p.add_mutually_exclusive_group()
    mode.add_argument("--dry-run", action="store_true", help="只算比例与阻断（默认）")
    mode.add_argument("--apply", action="store_true", help="写 A11")
    led = p.add_mutually_exclusive_group()
    led.add_argument("--ledger", action="store_true", help="放回后写 A13（终轮记账）")
    led.add_argument("--no-ledger", dest="no_ledger", action="store_true",
                     help="只改 A11，不记账（中间轮）")
    p.add_argument("--force", action="store_true", help="忽略 ready+unchanged（选篇用）")
    p.add_argument("--limit", type=int, help="只处理前 N 篇（小批验证）")
    p.add_argument("--workers", type=int, default=1)
    p.add_argument("--layer", choices=("L5", "L6"), action="append")
    p.add_argument("--segment-dir", help="chunk/segment 目录")
    p.add_argument("--root", help="corpus/ingest 目录")
    p.add_argument("--manifest", help="A1 docs/MANIFEST.json")
    p.add_argument("--human-final-decision", action="store_true",
                   help="按最新 qa_need_human_<戳>.jsonl 写回 A11（不读治理前档案）")
    return p


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    if args.human_final_decision:
        from tools.chunk.qa import exit_gate as eg
        chunk_root = cc.chunk_root()
        return eg.apply_human_final_decision(
            manifest_path=store.default_path(chunk_root),
            chunk_root=chunk_root)
    seg_dir = Path(args.segment_dir) if args.segment_dir else cc.dir("segment")
    chunk_root = Path(seg_dir).parent
    try:
        scope = sc.resolve(corpus=args.corpus, group=args.group, new_only=args.new_only,
                           changed_only=args.changed_only, all_docs=args.all_docs,
                           ingest_root=Path(args.root) if args.root else None,
                           manifest_path=Path(args.manifest) if args.manifest else None,
                           chunk_root=chunk_root,
                           chunk_rows=store.read(store.default_path(chunk_root)),
                           force=args.force,
                           layers=tuple(args.layer or ("L5", "L6")))
    except sc.ScopeError as exc:
        print(f"[usage] {exc}", file=sys.stderr)
        return 2
    try:
        cfg = dict(cc.load()["l5_6"]["qa"])
    except KeyError as exc:
        print(f"[usage] {exc}", file=sys.stderr)
        return 2
    print(sc.format_plan(scope, limit=3))
    out = run(scope, cfg=cfg, segment_dir=seg_dir, chunk_root=chunk_root,
              apply=args.apply, ledger=args.ledger, workers=args.workers,
              limit=args.limit)
    results = out["results"]
    blocked = {c: v for c, v in results.items() if v.get("blocked_reason")}
    failed = {c: v for c, v in results.items() if v.get("status") == "failed"}
    changed = sum(1 for v in results.values() if v.get("changed"))
    ratios = sorted(float(v.get("R_full_type_reclassify", 0.0)) for v in results.values())
    unknown = sum(len(v.get("still_unknown_spans") or []) for v in results.values())
    n = len(ratios)
    print(f"[{'apply' if args.apply else 'dry-run'}] {len(results)} 篇 / 改动 {changed}"
          f" / 阻断 {len(blocked)} / 失败 {len(failed)}"
          f" / R_full p50={(ratios[n // 2] if n else 0.0):.3f}"
          f" max={(ratios[-1] if n else 0.0):.3f}"
          f" / unknown 区间 {unknown}")
    for cid, v in list(blocked.items())[:5]:
        print(f"  blocked {cid}: {v['blocked_reason']} ratio={v.get('ratio')}", file=sys.stderr)
    for cid, v in list(failed.items())[:5]:
        print(f"  failed {cid}: {v['error']}", file=sys.stderr)

    ledger_out = None
    if args.ledger and args.apply:
        if blocked or failed:
            print("[ledger] 跳过记账：存在阻断或失败（先修复再重跑）", file=sys.stderr)
            return 1
        try:
            ledger_out = commit_ledger(results, scope=scope, segment_dir=seg_dir,
                                       chunk_root=chunk_root, run_id=out["run_id"])
        except Exception as exc:                      # noqa: BLE001  （记账已回滚，A11 保留）
            print(f"[ledger:fail] {exc}", file=sys.stderr)
            return 1
        print(f"[ledger] A13 {ledger_out['rows']} 行（新增 {ledger_out['added']}"
              f" / 更新 {ledger_out['updated']}）/ 备份 {ledger_out['backup_dir']}")

    if args.apply:
        report = write_report(out, chunk_root=chunk_root, ledger_out=ledger_out)
        print(f"[report] {report}")
    return 1 if (blocked or failed) else 0


if __name__ == "__main__":
    raise SystemExit(main())
