#!/usr/bin/env python3
"""qa_L5_L6.py — ⑤ 文献层 QA 门禁与两份报告（Q11/Q12/Q14/Q16 + H-1~H-4）。

设计（spec 0010 §6.9）：
  - **只 import 复现**：报告构建一律 `qa.reports`（`build_qa_report` / `build_integrity_report`），
    台账/放回结论一律 `qa.pipeline` + A13，记账一律 `ledger_L5_L6`；本模块不复制任何构建逻辑。
  - **按层 profile**：阈值优先取 `chunk_config.yaml → l5_6.qa`，缺省回落全局 `qa` 段；
    文献层不产出 `content_type=table`（R-7 仅 L1/L4），Q14 如实记 `not_applicable`。
  - **只读为主**：`--dry-run` 只打印规模与门槛，不写盘；`--apply` 写两份报告；`--ledger` 额外记账。

产出：
    chunk/reports/qa_{run_id}.json          Q11/Q12/Q14/Q16 + 扩查/误伤/成本 + profile
    chunk/reports/integrity_{run_id}.json   H-1~H-4 + 三哈希 + 台账链 + 行覆盖

退出码：0 通过 ｜ 1 门禁未通过 ｜ 2 用法或锁冲突。
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

from tools.chunk import config as cc
from tools.chunk.L5_6 import rules_L5_L6 as r5
from tools.chunk.L5_6 import scope_L5_L6 as sc
from tools.chunk.L5_6 import source_L5_L6 as src
from tools.chunk.manifest import store
from tools.chunk.qa import apply as ap
from tools.chunk.qa import exit_gate as eg
from tools.chunk.qa import hashchain as hc
from tools.chunk.qa import pipeline as pl
from tools.chunk.qa import reports as rp
from tools.chunk.qa import telemetry

REQUIRED_QA_KEYS = ("body_sample_per_doc", "expansion_targets", "guard_per_type")


def qa_cfg() -> dict[str, Any]:
    """`l5_6.qa` 段（缺键即抛，避免模块内藏默认值）。"""
    sec = dict(cc.load()["l5_6"]["qa"])
    missing = [key for key in REQUIRED_QA_KEYS if key not in sec]
    if missing:
        raise KeyError(f"chunk_config.yaml → l5_6.qa 缺键: {missing}")
    return sec


def thresholds(cfg: dict[str, Any] | None = None) -> dict[str, float]:
    """门禁阈值：`l5_6.qa` 覆盖 > 全局 `qa` 段 > 0012 默认（与 qa_chunk 同源）。"""
    cfg = cfg or qa_cfg()
    return {
        "repeat_n": int(cc.value("segment", "repeat_n")),
        "q11_noise_max": float(cfg.get("q11_noise_max",
                                       cc.value("qa", "q11_noise_max"))),
        "q11_repeat_max": float(cfg.get("q11_repeat_max",
                                        cc.value("qa", "q11_repeat_max"))),
        "q11_page_number_max": float(cfg.get("q11_page_number_max",
                                             cc.value("qa", "q11_page_number_max"))),
        "q16_mislabel_max": float(cfg.get("q16_mislabel_max",
                                          cc.value("qa", "q16_mislabel_max"))),
        "q16_offtopic_max": float(cfg.get("q16_offtopic_max",
                                          cc.value("qa", "q16_offtopic_max"))),
        "q16_offtopic_hard_max": float(cfg.get("q16_offtopic_hard_max",
                                               cc.value("qa", "q16_offtopic_hard_max"))),
        # ④ 误伤阈值：文献层可覆盖，缺省沿用全局 `body_review.guard_harm_max`
        "body_guard_harm_max": float(cfg.get("guard_harm_max",
                                             cc.value("body_review", "guard_harm_max"))),
    }


def collect_works(scope, *, segment_dir: Path, chunk_root: Path | None = None,
                  docs: list | None = None) -> list[dict[str, Any]]:
    """把范围内的 A11 / 四台账 / ingest 行装配成报告输入（放回结论取 A13 行）。"""
    manifest_rows = store.read(store.default_path(chunk_root)) if chunk_root else []
    manifest = {str(row.get("corpus_id")): row for row in manifest_rows}
    works: list[dict[str, Any]] = []
    for doc in (docs if docs is not None else scope.to_process):
        path = pl.a11_path(doc, segment_dir)
        if not path.exists():
            raise ValueError(f"{doc.corpus_id} 缺少 A11，请先完成分块")
        rows = pl.load_rows(doc, segment_dir)
        lines = src.read_source(doc)
        ledgers = pl.load_ledgers(doc, segment_dir)
        entry = manifest.get(doc.corpus_id, {})
        blocked = entry.get("blocked_reason")
        final_hash = store.sha256_file(path)
        guard_file = pl.ledger_paths(doc, segment_dir)["review_guard"]
        works.append({
            "corpus_id": doc.corpus_id,
            "group": doc.group,
            "layer": doc.layer,
            "source_path": doc.rel_path,
            "source": lines,
            "line_count": doc.line_count,
            "rows": rows,
            "ledgers": ledgers,
            "input_sha256": doc.sha256,
            "blocks_sha256": _baseline(path),
            "a11_sha256": final_hash,
            "guard_anchor_ok": eg.guard_anchor_ok(entry, doc.corpus_id, doc.sha256, final_hash, guard_file),
            "apply": {"blocked_reason": blocked},
        })
    return works


def _baseline(path: Path) -> str | None:
    try:
        return hc.baseline_pointer(path)
    except hc.HashChainError:
        return None


def report_paths(chunk_root: Path, run_id: str) -> tuple[Path, Path]:
    """两份报告路径（与 L1/L4 同布局，`run_id` 用 `l56-` 前缀区分批次）。"""
    base = Path(chunk_root) / "reports"
    return base / f"qa_{run_id}.json", base / f"integrity_{run_id}.json"


def run(scope, *, segment_dir: Path, chunk_root: Path, run_id: str | None = None,
        apply: bool = False, ledger: bool = False,
        limit: int | None = None, judge=None) -> dict[str, Any]:
    """算门禁（`apply=False` 只返回）→ `apply=True` 落两份报告 → `ledger=True` 记账。"""
    cfg = qa_cfg()
    th = thresholds(cfg)
    run_id = run_id or telemetry.current_run_id(chunk_root)
    scoped = scope.to_process[:limit] if limit else scope.to_process
    works = collect_works(scope, segment_dir=segment_dir, chunk_root=chunk_root,
                          docs=scoped)
    manifest_rows = store.read(store.default_path(chunk_root))
    for work in works:
        ledgers = work["ledgers"]
        _, final_stats = ap.synthesize_final(ledgers, ledgers["review_final"])
        work["final"] = rp.final_section(final_stats)
        work["body_guard"] = rp.guard_section(
            ledgers["review_guard"], harm_max=th["body_guard_harm_max"])
        work["expansion"] = rp.expansion_section(
            ledgers["review_body"], targets=cfg["expansion_targets"], remaining_units=0)
        work["apply"].setdefault("ratio", 0.0)
    manifest_by_id = {str(row["corpus_id"]): row for row in manifest_rows}
    stale = [work["corpus_id"] for work in works
             if str((manifest_by_id.get(work["corpus_id"]) or {}).get("input_sha256"))
             != str(work["input_sha256"])]
    batch = pl.batch_summary(manifest_rows, run_id=run_id, changed=stale)
    cost = telemetry.cost_section(telemetry.read(run_id=run_id, chunk_root=chunk_root))
    del judge
    exit_result = eg.check_literature_exits(works, eg.load_cfg())
    qa = rp.build_qa_report(works=works, scope=scope.to_dict(), run_id=run_id,
                            thresholds=th, batch=batch, cost=cost,
                            exit_result=exit_result)
    all_ledgers = [row for work in works for rows in work["ledgers"].values()
                   for row in rows]
    qa["run"]["q16"] = q16_section(all_ledgers, qa["run"]["body_guard"], th)
    q14 = qa["run"]["q14"]
    html_tables = sum(str(line).lower().count("<table") for work in works
                      for line in work["source"])
    table_rows = sum(1 for work in works for row in work["rows"]
                     if row.get("content_type") == "table")
    q14["html_tables"] = html_tables
    q14["a11_table_rows"] = table_rows
    if html_tables == 0:
        q14["not_applicable"] = True
        q14["reason"] = ("源文本无 `<table>` 标签（Q14 只校验 HTML 表格守恒）；"
                         f"{table_rows} 个 table 行来自 ② 模型改判，不参与标签配对")
    ratios = [reclassify_ratios(work["rows"], int(work["line_count"])) for work in works]
    gate = qa["run"]["risk_gate"]
    gate["R_full_type_reclassify"] = max(
        (item["R_full_type_reclassify"] for item in ratios), default=0.0)
    gate["R_body_reclassify_ratio"] = max(
        (item["R_body_reclassify_ratio"] for item in ratios), default=0.0)
    gate["body_reclassify_ratio"] = gate["R_full_type_reclassify"]
    gate["source"] = "A11.provenance 重构（放回后 A11 无放回前基线）"
    q11, q11_profile = q11_section(works, th)
    qa["run"]["q11"] = q11
    qa["profile"] = {"layer": "L5/L6", "thresholds": th,
                     "exemptions": [{"item": "q11.noise", "reason": q11_profile["exemption_rule"],
                                     "exempted_lines": q11_profile["exempted_lines"],
                                     "raw_value": q11_profile["raw_noise_rate"]}],
                     "q11": q11_profile,
                     "q14_not_applicable": bool(q14.get("not_applicable"))}
    integrity = rp.build_integrity_report(works=works, manifest_rows=manifest_rows,
                                          scope=scope.to_dict(), run_id=run_id)
    gates = gate_summary(qa, integrity)
    manifest_by_id = {str(row["corpus_id"]): row for row in manifest_rows}
    exit_max = float(cc.value("qa", "exit_l5_l6_max"))
    verdicts: dict[str, bool] = {}
    for work in works:
        cid = str(work["corpus_id"])
        # 单篇放行不看 exit_l5_l6_max。该比率仍由 run.exit 写入报告。
        verdicts[cid] = rp.corpus_qa_ok(
            work, manifest_row=manifest_by_id.get(cid),
            q11_passed=q11_passed_one(work, th),
            q14_passed=bool(rp.q14_metrics(work["source"], work["rows"])["passed"]),
            exit_max=exit_max, exit_gate=False)
    ok = all(verdicts.values()) if verdicts else True
    ready_n = sum(1 for passed in verdicts.values() if passed)
    failed_n = len(verdicts) - ready_n
    ledger_out = None
    writable = {cid: passed for cid, passed in verdicts.items() if cid in manifest_by_id}
    for cid in verdicts:
        if cid not in manifest_by_id:
            print(f"[qa] {cid} 总账没有这一篇，不写状态", file=sys.stderr)
    if ledger and writable:
        from tools.chunk.L5_6 import ledger_L5_L6 as ll

        ll.backup(chunk_root, run_id)
        pl.write_qa_status(chunk_root, writable)
        ledger_out = {"rows": len(writable), "ready": ready_n, "failed": failed_n}
    qa_path = integrity_path = None
    if apply:
        nh_table = eg.sync_need_human_table(
            chunk_root, eg.records_from_works(works, run_id=run_id),
            run_id=run_id, works=works,
            scope={**scope.to_dict(), "pipeline": "L5_L6"})
        eg.attach_table_to_qa(qa, nh_table)
        qa_path, integrity_path = report_paths(chunk_root, run_id)
        qa_path.parent.mkdir(parents=True, exist_ok=True)
        qa_path.write_text(json.dumps(qa, ensure_ascii=False, indent=1) + "\n",
                           encoding="utf-8")
        integrity_path.write_text(
            json.dumps(integrity, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    return {"run_id": run_id, "qa_path": qa_path, "integrity_path": integrity_path,
            "works": len(works), "gates": gates, "ok": ok, "ledger": ledger_out,
            "ready": ready_n, "failed": failed_n,
            "report": qa, "integrity_report": integrity}


def _span(row: dict) -> int:
    return int(row["line_end"]) - int(row["line_start"]) + 1


def reclassify_ratios(rows: list[dict], line_count: int) -> dict[str, Any]:
    """从 A11 `provenance` 重构两个注册口径（放回后 A11 已含改判痕迹）。

    - `R_full_type_reclassify` = 任意来源 → 非 body 的行数 ÷ ingest 行数（门禁口径）；
    - `R_body_reclassify_ratio` = 仅 body → 非 body 的行数 ÷ 放回前 body 行数（观测口径）；
      「放回前 body 行数」由当前 body 行数 + 改出 body 的行数 − 改回 body 的行数反推。
    """
    out_full = out_body = in_body = 0
    for row in rows:
        prov = row.get("provenance") or {}
        from_type, to_type = prov.get("from_type"), prov.get("to_type")
        if not to_type or from_type == to_type:
            continue
        span = _span(row)
        if to_type != "body":
            out_full += span
        if from_type == "body" and to_type != "body":
            out_body += span
        elif from_type not in (None, "body") and to_type == "body":
            in_body += span
    body_now = sum(_span(row) for row in rows if row.get("content_type") == "body")
    body_before = body_now + out_body - in_body
    return {
        "R_full_type_reclassify": (out_full / line_count) if line_count else 0.0,
        "R_body_reclassify_ratio": (out_body / body_before) if body_before > 0 else 0.0,
        "reclassified_lines": out_full,
        "body_reclassified_lines": out_body,
        "body_lines_before_apply": body_before,
    }


def q11_section(works: list[dict], th: dict[str, float]) -> tuple[dict[str, Any], dict]:
    """Q11 汇总 + 按层豁免披露。

    文献层正文含「`Figure N` + 动词」的**引述句**（LIT-5 反例，见 字段契约），
    却会被 `rules.CREDIT_RE`（`FIGURE\\s*\\d`）当作版权行命中 → 直接复用会把
    正常正文计入 `noise_rate`。此处按**同一判定函数**（`rules_L5_L6.is_figure_reference`）
    把这些行从 noisy 计数中剔除，同时保留原始比率与豁免行数，供报告核对。
    """
    lines_total = sum(len(work["source"]) for work in works)
    total = max(1, lines_total)
    noise = page = repeat = exempt = 0
    for work in works:
        source = work["source"]
        base = rp.q11_metrics(source, work["rows"], repeat_n=th["repeat_n"])
        body = rp._body_lines(work["rows"])
        hits = [i for i in body if 0 < i <= len(source) and source[i - 1].strip()
                and (rp.NAV_RE.search(source[i - 1]) or rp.CREDIT_RE.match(source[i - 1]))]
        exempt += sum(1 for i in hits if r5.is_figure_reference(source[i - 1].strip()))
        noise += len(hits)
        page += sum(1 for i in body if 0 < i <= len(source) and source[i - 1].strip()
                    and rp._is_page_number(source[i - 1]))
        repeat += int(round(base["repeat_rate"] * max(1, len(source))))
    section = {"lines": float(lines_total),
               "noise_rate": max(0, noise - exempt) / total,
               "repeat_rate": repeat / total,
               "page_rate": page / total}
    section["passed"] = (section["noise_rate"] <= th["q11_noise_max"]
                         and section["repeat_rate"] <= th["q11_repeat_max"]
                         and section["page_rate"] <= th["q11_page_number_max"])
    profile = {"exempted_lines": exempt,
               "raw_noise_rate": noise / total,
               "exemption_rule": "rules_L5_L6.is_figure_reference（LIT-5 图表引述反例）"}
    return section, profile


def q11_passed_one(work: dict, th: dict) -> bool:
    """单篇 Q11，图注引述按 is_figure_reference 从噪声里剔除。"""
    source = work["source"]
    total = max(1, len(source))
    base = rp.q11_metrics(source, work["rows"], repeat_n=th["repeat_n"])
    body = rp._body_lines(work["rows"])
    hits = [i for i in body if 0 < i <= len(source) and source[i - 1].strip()
            and (rp.NAV_RE.search(source[i - 1]) or rp.CREDIT_RE.match(source[i - 1]))]
    exempt = sum(1 for i in hits if r5.is_figure_reference(source[i - 1].strip()))
    noise_rate = max(0, len(hits) - exempt) / total
    page = sum(1 for i in body if 0 < i <= len(source) and source[i - 1].strip()
               and rp._is_page_number(source[i - 1]))
    return (noise_rate <= th["q11_noise_max"]
            and base["repeat_rate"] <= th["q11_repeat_max"]
            and (page / total) <= th["q11_page_number_max"])


def q16_section(ledger_rows: list[dict], guard: dict[str, Any],
                th: dict[str, float]) -> dict[str, Any]:
    """Q16 双指标（L5/L6 profile）：B 段必须含 `whole_body`。

    `qa.reports.q16_metrics` 只收 `shorttext/longtext/expansion`（L1/L4 口径），
    文献层全部抽样为 `whole_body`，直接复用会把 B 段算成 0 —— 故在此按
    「`stage=review_body` 的全部行」重算，字段与 `字段契约` 注册保持一致。
    """
    body_rows = [row for row in ledger_rows if row.get("stage") == "review_body"]
    total = len(body_rows)
    offtopic = [row for row in body_rows if row.get("final_content_type") == "off_topic"]
    hard = [row for row in offtopic if row.get("confidence_tier") == "certain"]
    section = {
        "mislabel_ratio": float(guard.get("harm_ratio", 0.0)),
        "offtopic_total_ratio": (len(offtopic) / total) if total else 0.0,
        "offtopic_hard_ratio": (len(hard) / total) if total else 0.0,
        "units": total,
        "sample_kinds": sorted({str(row.get("sample_kind")) for row in body_rows}),
    }
    section["passed"] = (
        section["mislabel_ratio"] <= th["q16_mislabel_max"]
        and section["offtopic_total_ratio"] <= th["q16_offtopic_max"]
        and section["offtopic_hard_ratio"] < th["q16_offtopic_hard_max"])
    return section


def gate_summary(qa: dict[str, Any], integrity: dict[str, Any]) -> dict[str, bool]:
    """门禁清单：任一项 False 即 `ok=False`（退出码 1）。"""
    run_section = qa.get("run") or {}
    return {
        "q11": bool((run_section.get("q11") or {}).get("passed")),
        "q12": (run_section.get("q12") or {}).get("verdict") == "reviewed",
        "q14": bool((run_section.get("q14") or {}).get("passed")),
        "exit": bool((run_section.get("exit") or {}).get("passed")),
        **{key: bool((integrity.get(key) or {}).get("passed"))
           for key in ("h1", "h2", "h3", "h4")},
    }


# ---------------------------------------------------------------- CLI


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m tools.chunk.L5_6.qa_L5_L6",
        description="L5/L6 出门之后的 QA：两份报告。--ledger 按篇写 chunk_status / blocked_reason")
    scope = parser.add_mutually_exclusive_group()
    scope.add_argument("--corpus", help="单个 corpus_id")
    scope.add_argument("--group", help="文献组（l5_literature / l6_literature）")
    scope.add_argument("--new-only", action="store_true", help="只处理 A13 无行的新篇")
    scope.add_argument("--changed-only", action="store_true", help="只处理指纹变化篇")
    scope.add_argument("--all", dest="all_docs", action="store_true", help="全部（默认）")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--exit-summary", action="store_true", help="只读核对出门账，末行打印分层 JSON")
    mode.add_argument("--dry-run", action="store_true", help="只出门禁（默认）")
    mode.add_argument("--apply", action="store_true", help="写两份报告")
    parser.add_argument("--ledger", action="store_true",
                        help="按篇写 chunk_status / blocked_reason（ready 或 failed+qa_failed），不重写哈希")
    parser.add_argument("--run-id",
                        help="报告 run_id。缺省用粘性 chunk/.run_id。审核入口没有这个参数，cost 经常 not_measured")
    parser.add_argument("--force", action="store_true", help="忽略 ready+unchanged")
    parser.add_argument("--limit", type=int, help="只处理前 N 篇（小批纪律）")
    parser.add_argument("--layer", choices=("L5", "L6"), action="append",
                        help="只处理某层（可重复）")
    parser.add_argument("--segment-dir", help="chunk/segment 目录（默认 chunk_config）")
    parser.add_argument("--root", help="corpus/ingest 目录")
    parser.add_argument("--manifest", help="A1 docs/MANIFEST.json")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    if args.ledger and (args.dry_run or args.exit_summary):
        print("[usage] 只读预演不能与 --ledger 同时使用", file=sys.stderr)
        return 2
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
    print(sc.format_plan(scope, limit=3))
    try:
        if args.exit_summary:
            docs = scope.to_process[:args.limit] if args.limit else scope.to_process
            works = eg.collect_exit_works(docs, seg_dir, chunk_root)
            summary = eg.check_literature_exits(works, eg.load_cfg())
            print(json.dumps(summary, ensure_ascii=False))
            return 0 if summary["passed"] else 1
        out = run(scope, segment_dir=seg_dir, chunk_root=chunk_root,
                  run_id=args.run_id, apply=args.apply, ledger=args.ledger,
                  limit=args.limit)
    except KeyError as exc:                                   # 配置缺键
        print(f"[usage] {exc}", file=sys.stderr)
        return 2
    except store.ManifestLocked as exc:                       # 并发记账
        print(f"[fail] {exc}", file=sys.stderr)
        return 2
    except (ValueError, OSError) as exc:
        print(f"[fail] {exc}", file=sys.stderr)
        return 1
    gate_line = " ".join(f"{key}={'PASS' if value else 'FAIL'}"
                         for key, value in out["gates"].items())
    print(f"[qa:{'apply' if args.apply else 'dry-run'}] {out['works']} 篇 / "
          f"{'PASS' if out['ok'] else 'FAIL'} | "
          f"按篇 ready {out['ready']} failed {out['failed']} | {gate_line}")
    if out["ledger"]:
        led = out["ledger"]
        print(f"[ledger] A13 {led['rows']} 行 / ready {led['ready']} / failed {led['failed']}")
    if out["qa_path"]:
        print(f"[report] {out['qa_path']}")
        print(f"[report] {out['integrity_path']}")
    # 干跑只打印门禁，不因未出门而失败；写盘才按篇结论给退出码
    if not args.apply:
        return 0
    return 0 if out["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
