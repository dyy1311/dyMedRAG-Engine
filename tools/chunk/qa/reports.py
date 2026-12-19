#!/usr/bin/env python3
"""reports.py — 两份报告的唯一定义（0012 FR-17/§7.4）。

    qa_{run_id}.json         一次运行的结论 + scope/run/batch 三层口径
    integrity_{run_id}.json  H-1~H-4 + 三个 sha256 + 台账链 + 行数守恒

口径纪律：
  - `run` 段只对本次 `to_process` 有效，不重算其它 corpus；
  - `batch` 段只从 manifest 汇总，不重算指标；
  - Q15 废止；Q16 的 A（误标率）取 ④ 误伤率、B（离题率）取 ② 台账。
"""
from __future__ import annotations

from collections import Counter
from typing import Any, Iterable

from tools.chunk.qa import apply as ap
from tools.chunk.qa import exit_gate as eg
from tools.chunk.qa import ledger as lg
from tools.chunk.segment.rules import (
    CREDIT_RE as CREDIT_RE, NAV_RE, is_image_credit, _chapter_bounds, _is_page_number, _r6_eligible,
    BlockCoverageError, Block, validate_blocks_coverage,
)

Row = dict[str, Any]
REPLACEMENT_CHAR = "\ufffd"


def _body_lines(rows: Iterable[Row]) -> set[int]:
    """body 块覆盖的行号集合（blank 集合行不参与）。"""
    body: set[int] = set()
    for row in rows:
        if row.get("content_type") == "body" and not row.get("line_ranges"):
            body.update(range(int(row["line_start"]), int(row["line_end"]) + 1))
    return body


def q11_metrics(source: list[str], rows: list[Row], *, repeat_n: int) -> dict[str, Any]:
    """Q11：body 块内残留的 non-content 比例（分母 = ingest 总行数）。"""
    body = _body_lines(rows)
    total = max(1, len(source))
    page = sum(1 for i in body if source[i - 1].strip() and _is_page_number(source[i - 1]))
    noise = sum(1 for i in body if source[i - 1].strip()
                and (NAV_RE.search(source[i - 1]) or is_image_credit(source[i - 1])))
    counts = Counter(line.strip() for line in source if 0 < len(line.strip()) <= 40)
    repeat = 0
    for start, end in _chapter_bounds(source):
        window = list(range(start, min(start + 3, end))) + list(range(max(start, end - 3), end))
        for idx in sorted(set(window)):
            text = source[idx].strip()
            if not text or counts[text] < repeat_n or not _r6_eligible(source, idx):
                continue
            if idx + 1 in body:
                repeat += 1
    return {"lines": len(source), "noise_rate": noise / total,
            "repeat_rate": repeat / total, "page_rate": page / total}


def q14_metrics(source: list[str], rows: list[Row]) -> dict[str, Any]:
    """Q14 表格守恒：源 <table> 数 == A11 table 块内表数，且标签闭合。"""
    src_open = sum(line.lower().count("<table") for line in source)
    src_close = sum(line.lower().count("</table>") for line in source)
    in_blocks = 0
    for row in rows:
        if row.get("content_type") == "table":
            in_blocks += sum(source[i - 1].lower().count("<table")
                             for i in range(int(row["line_start"]),
                                            min(int(row["line_end"]), len(source)) + 1))
    return {"source_tables": src_open, "a11_tables": in_blocks,
            "paired": src_open == in_blocks,
            "passed": src_open == src_close == in_blocks}


def coverage_ok(rows: list[Row], line_count: int) -> bool:
    """A11 是否无缝覆盖 [1, line_count]（复用 rules 的唯一校验实现）。"""
    blocks = [Block(r["content_type"], int(r["line_start"]), int(r["line_end"]),
                    r["rule_id"], r["decided_by"], float(r["confidence"]), r.get("note", ""),
                    tuple(tuple(x) for x in r["line_ranges"]) if r.get("line_ranges") else None)
              for r in rows]
    try:
        validate_blocks_coverage(blocks, line_count)
    except BlockCoverageError:
        return False
    return True


def doc_exit_ok(work: dict[str, Any], exit_max: float) -> bool:
    """与报告使用相同的逐篇判定。独立调用时重新验证。"""
    result = eg.document_exit(work, exit_max, eg.load_cfg()["l1_l4_per_group"],
                              work.get("exit_reviews"))
    return result["passed"]


def corpus_qa_ok(work: dict[str, Any], *, manifest_row: dict[str, Any] | None,
                 q11_passed: bool, q14_passed: bool, exit_max: float,
                 exit_gate: bool = True) -> bool:
    """单篇 QA。不通过只把这一篇写成 failed + qa_failed。

    `exit_gate=False` 时不拿单篇出门率决定放行。L5/L6 与 2026-10-30 全量通过档一致：
    单篇看 Q11、Q14、覆盖和台账行哈希。出门率仍写入报告。
    """
    if not q11_passed or not q14_passed:
        return False
    rows = work["rows"]
    line_count = int(work.get("line_count") or len(work["source"]))
    if not coverage_ok(rows, line_count):
        return False
    if exit_gate and not doc_exit_ok(work, exit_max):
        return False
    if not work.get("input_sha256") or manifest_row is None:
        return False
    counts = dict(sorted(Counter(r["content_type"] for r in rows).items()))
    if len(manifest_row.get("ledgers") or []) != 4:
        return False
    if manifest_row.get("content_types") != counts:
        return False
    if manifest_row.get("a11_sha256") != work.get("a11_sha256"):
        return False
    for stage_rows in (work.get("ledgers") or {}).values():
        for row in stage_rows:
            if row.get("ledger_sha256") != lg.row_sha256(row):
                return False
    return True


def q16_metrics(ledger_rows: list[Row], guard: dict[str, Any]) -> dict[str, Any]:
    """Q16：A 误标率 = ④ 误伤率；B 离题率 = ② 中 off_topic 占比（硬指标取 certain）。"""
    body_rows = [r for r in ledger_rows
                 if r.get("stage") == "review_body" and r.get("sample_kind") in
                 ("shorttext", "longtext", "expansion")]
    total = len(body_rows)
    offtopic = [r for r in body_rows if r.get("final_content_type") == "off_topic"]
    hard = [r for r in offtopic if r.get("confidence_tier") == "certain"]
    return {"mislabel_ratio": float(guard.get("harm_ratio", 0.0)),
            "offtopic_total_ratio": (len(offtopic) / total) if total else 0.0,
            "offtopic_hard_ratio": (len(hard) / total) if total else 0.0,
            "units": total}


def body_review_counts(ledger_rows: list[Row]) -> dict[str, int]:
    """② 台账计数（按 sample_kind 与结论拆分）。"""
    body = [r for r in ledger_rows if r.get("stage") == "review_body"]
    return {
        "units": len(body),
        "shorttext": sum(r.get("sample_kind") == "shorttext" for r in body),
        "longtext": sum(r.get("sample_kind") == "longtext" for r in body),
        "expansion": sum(r.get("sample_kind") == "expansion" for r in body),
        "keep": sum(r.get("final_content_type") is None for r in body),
        "reclassify": sum(r.get("final_content_type") not in (None, "body") for r in body),
        "unsure": sum(r.get("confidence_tier") == "unsure" for r in body),
    }


def _merge_dicts(items: Iterable[dict[str, Any]], *, sum_keys: tuple[str, ...],
                 ratio_keys: tuple[str, ...]) -> dict[str, Any]:
    items = list(items)
    if not items:
        return {key: 0.0 for key in ratio_keys}
    out = {key: sum(float(item.get(key, 0.0)) for item in items) for key in sum_keys}
    for key in ratio_keys:
        out[key] = max((float(item.get(key, 0.0)) for item in items), default=0.0)
    return out


CALL_FAILURE_PREFIX = "eval_error: LLM调用失败"


def failure_section(works: list[dict[str, Any]]) -> dict[str, Any]:
    """模型调用失败/降级统计：从台账 `reason` 前缀推导，独立跑 qa 也可用。

    - `failed_units`：调用失败（重试耗尽/槽位缺失）而降级的单元；
    - `degraded_units`：所有 `eval_error:*`（含非法输出）降级的单元。
    """
    failed: dict[str, int] = {}
    degraded: dict[str, int] = {}
    for work in works:
        for stage, rows in (work.get("ledgers") or {}).items():
            for row in rows:
                reason = str(row.get("reason") or "")
                if not reason.startswith("eval_error"):
                    continue
                degraded[stage] = degraded.get(stage, 0) + 1
                if reason.startswith(CALL_FAILURE_PREFIX):
                    failed[stage] = failed.get(stage, 0) + 1
    return {"failed_units": sum(failed.values()), "by_stage": failed,
            "degraded_units": sum(degraded.values()), "degraded_by_stage": degraded,
            "source": "derived_from_ledgers"}


def build_qa_report(*, works: list[dict[str, Any]], scope: dict[str, Any],
                    run_id: str, thresholds: dict[str, float], batch: dict[str, Any],
                    cost: dict[str, Any] | None = None,
                    exit_result: dict[str, Any] | None = None) -> dict[str, Any]:
    """`qa_{run_id}.json`：Q11/Q12/Q14 + 放回后误判率出门 + need_human 块清单。"""
    per_work = []
    blocked = []
    expansions = []
    guards = []
    finals = []
    reviews = []
    all_ledgers: list[Row] = []
    for work in works:
        rows = work["rows"]
        source = work["source"]
        ledgers = work.get("ledgers") or {}
        all_ledgers.extend(row for stage_rows in ledgers.values() for row in stage_rows)
        per_work.append({
            "corpus_id": work["corpus_id"],
            **({"exit": work["exit"]} if "exit" in work else {}),
            "q11": q11_metrics(source, rows, repeat_n=int(thresholds.get("repeat_n", 8))),
            "q14": q14_metrics(source, rows),
            "coverage": coverage_ok(rows, work.get("line_count", len(source))),
            "replacement_chars": sum(
                1 for row in rows if row.get("content_type") == "body"
                for i in range(int(row["line_start"]), int(row["line_end"]) + 1)
                if 0 < i <= len(source) and REPLACEMENT_CHAR in source[i - 1]),
        })
        verdict = (work.get("apply") or {})
        if verdict.get("blocked_reason"):
            blocked.append({"corpus_id": work["corpus_id"],
                            "reason": verdict["blocked_reason"]})
        for key, bucket in (("review", reviews), ("final", finals),
                            ("body_guard", guards)):
            if work.get(key):
                bucket.append({"corpus_id": work["corpus_id"], **work[key]})
        expansion_detail = work.get("expansion") or (work.get("review") or {}).get("expansion")
        if expansion_detail:
            expansions.append(expansion_detail)

    q11 = _merge_dicts((item["q11"] for item in per_work),
                       sum_keys=("lines",), ratio_keys=("noise_rate", "repeat_rate",
                                                        "page_rate"))
    q11["passed"] = (q11.get("noise_rate", 0) <= thresholds.get("q11_noise_max", 0.005)
                     and q11.get("repeat_rate", 0) <= thresholds.get("q11_repeat_max", 0.005)
                     and q11.get("page_rate", 0) <= thresholds.get("q11_page_number_max", 0.002))
    q14 = {"source_tables": sum(item["q14"]["source_tables"] for item in per_work),
           "a11_tables": sum(item["q14"]["a11_tables"] for item in per_work),
           "paired": all(item["q14"]["paired"] for item in per_work) if per_work else True,
           "passed": all(item["q14"]["passed"] for item in per_work) if per_work else True}
    q12 = {"sampled": len(per_work),
           "conserved": sum(1 for item in per_work if item["coverage"]),
           "table_conserved": sum(1 for item in per_work if item["q14"]["passed"]),
           "replacement_chars": sum(item["replacement_chars"] for item in per_work),
           "verdict": "reviewed" if all(item["coverage"] for item in per_work) else "return"}
    guard_total = {"sampled": sum(int(g.get("sampled", 0)) for g in guards),
                   "harmful": sum(int(g.get("harmful", 0)) for g in guards)}
    guard_ratio = (guard_total["harmful"] / guard_total["sampled"]) if guard_total["sampled"] else 0.0
    guard_report = ap.guard_stats(guard_total["sampled"], guard_total["harmful"],
                                  harm_max=thresholds.get("guard_harm_max", 0.05))
    guard_report["invalid"] = sum(g.get("invalid", 0) for g in guards)
    guard_report["per_type"] = [item for g in guards for item in g.get("per_type", [])]
    guard_report["no_body_no_type"] = sorted({name for g in guards
                                              for name in g.get("no_body_no_type", [])})
    q16 = q16_metrics(all_ledgers, {"harm_ratio": guard_ratio})
    q16["passed"] = (q16["mislabel_ratio"] <= thresholds.get("q16_mislabel_max", 0.07)
                     and q16["offtopic_total_ratio"] <= thresholds.get("q16_offtopic_max", 0.22)
                     and q16["offtopic_hard_ratio"] < thresholds.get("q16_offtopic_hard_max", 0.10))
    closed = all(item.get("closed", True) for item in expansions) if expansions else True
    expansion = {"triggered_types": sorted({t for item in expansions
                                            for t in item.get("triggered_types", [])}),
                 "rounds": [r for item in expansions for r in item.get("rounds", [])],
                 "closed": closed}
    need_spans = [span for f in finals
                  for span in (f.get("spans") or f.get("still_unknown_spans") or [])]
    by_reason: dict[str, int] = {}
    for span in need_spans:
        key = str(span.get("reason") or "unknown")
        by_reason[key] = by_reason.get(key, 0) + 1
    need_gate = bool(thresholds.get("still_unknown_gate", False))
    final_section = {"units": sum(int(f.get("units", 0)) for f in finals),
                     "resolved": sum(int(f.get("resolved", 0)) for f in finals),
                     # 终态实体（A11 `content_type=need_human`）：不回 ②-1、不进 0005，
                     # 只交人工裁决；`still_unknown` 为历史字段名，含义=need_human 区间数。
                     "still_unknown": len(need_spans),
                     "need_human": len(need_spans),
                     "need_human_lines": sum(int(s["line_end"]) - int(s["line_start"]) + 1
                                             for s in need_spans),
                     "by_reason": dict(sorted(by_reason.items())),
                     "spans": need_spans,
                     "gate": need_gate,
                     "gated": need_gate and bool(need_spans)}
    review_counts = body_review_counts(all_ledgers)
    ratios = [float((w.get("apply") or {}).get("ratio", 0.0)) for w in works]
    exit_section = exit_result or {"passed": True, "l1_l4": {}, "l5_l6": {}}
    need_blocks = eg.records_from_works(works)
    cost_section: dict[str, Any] = {"llm_calls": None, "by_stage": {},
                                    "elapsed_s": None, "source": "not_measured"}
    if cost:
        cost_section.update(cost)
    cost_section["failures"] = failure_section(works)
    measured_failed = {key: int(val.get("failed", 0))
                       for key, val in (cost_section.get("by_stage") or {}).items()
                       if int(val.get("failed", 0))}
    if measured_failed:
        cost_section["failures"]["failed_packets"] = measured_failed
        cost_section["failures"]["source"] = "measured+ledgers"
    return {
        "schema_version": 2, "run_id": run_id,
        "generated_at": None,
        "scope": scope,
        "run": {"corpora": [w["corpus_id"] for w in works],
                "q11": q11, "q12": q12, "q14": q14, "q16": q16,
                "body_review": review_counts,
                "expansion": expansion,
                "final": final_section,
                "need_human_blocks": need_blocks,
                "body_guard": guard_report,
                "exit": exit_section,
                "risk_gate": {"body_reclassify_ratio": max(ratios, default=0.0),
                              "blocked": blocked},
                "review_status": ("return" if (blocked or not closed
                                               or final_section["gated"]
                                               or not exit_section.get("passed", True))
                                  else "reviewed"),
                "per_work": per_work},
        "batch": batch,
        "cost": cost_section,
    }


def build_integrity_report(*, works: list[dict[str, Any]], manifest_rows: list[Row],
                           scope: dict[str, Any], run_id: str) -> dict[str, Any]:
    """`integrity_{run_id}.json`：H-1~H-4 + 三哈希 + 台账链 + 行数守恒。"""
    manifest_by_id = {str(r.get("corpus_id")): r for r in manifest_rows}
    coverage: list[Row] = []
    ledger_chain: list[Row] = []
    h1 = h2 = h3 = h4 = True
    for work in works:
        cid = str(work["corpus_id"])
        rows = work["rows"]
        line_count = int(work.get("line_count", len(work["source"])))
        ok = coverage_ok(rows, line_count)
        covered = sum(int(e) - int(s) + 1 for r in rows
                      for s, e in (r.get("line_ranges")
                                   or [[r["line_start"], r["line_end"]]]))
        coverage.append({"corpus_id": cid, "line_count": line_count,
                         "covered": covered, "ok": ok})
        h4 = h4 and ok

        entry = manifest_by_id.get(cid)
        h2 = h2 and entry is not None
        h1 = h1 and bool(work.get("input_sha256"))
        if entry is not None:
            counts = dict(sorted(Counter(r["content_type"] for r in rows).items()))
            refs_ok = len(entry.get("ledgers") or []) == 4
            h3 = h3 and refs_ok and entry.get("content_types") == counts
            h3 = h3 and entry.get("a11_sha256") == work.get("a11_sha256")
        for stage, stage_rows in (work.get("ledgers") or {}).items():
            for row in stage_rows:
                verified = row.get("ledger_sha256") == lg.row_sha256(row)
                ledger_chain.append({"ledger_id": lg.ledger_id(cid, stage),
                                     "review_id": row.get("review_id"),
                                     "sha256": row.get("ledger_sha256"),
                                     "verified": verified})
                h3 = h3 and verified
    return {
        "schema_version": 2, "run_id": run_id, "scope": scope,
        "h1": {"passed": h1, "details": "ingest 只读：input_sha256 均有 MANIFEST 锚点"},
        "h2": {"passed": h2, "details": "无悬空账本：每篇 A11 恰对应 1 行 manifest"},
        "h3": {"passed": h3,
               "details": "content_types == A11 聚合；a11_sha256 一致；4 条台账哈希自洽"},
        "h4": {"passed": h4, "details": "A11 内容块 ∪ blank 集合 = [1,N]"},
        "sha256": {"input": {w["corpus_id"]: w.get("input_sha256") for w in works},
                   "blocks": {w["corpus_id"]: w.get("blocks_sha256") for w in works},
                   "a11": {w["corpus_id"]: w.get("a11_sha256") for w in works}},
        "ledgers": ledger_chain,
        "coverage": coverage,
    }


# ---------------------------------------------------------------------------
# 从台账推导的报告段（qa 作为独立步骤运行时没有内存结果可用）
# ---------------------------------------------------------------------------
def final_section(stats: dict[str, int], rows: Iterable[Row] | None = None) -> dict[str, Any]:
    """③ 终审统计 + `need_human` 实体清单（不依赖运行内存）。

    - `units` / `resolved`：合成阶段的终审单元数与已解决数；
    - `still_unknown` / `need_human`：A11 中 `content_type=need_human` 的**区间数**
      （旧字段名保留兼容，含义已从"回退到 unknown 的事件数"改为"终态实体数"）；
    - `need_human_lines` / `spans`：行数与 `[{corpus_id,line_start,line_end,reason}]`；
    - `by_reason`：`final_unsure` / `final_uncovered` / `final_keep_on_unknown` 三组计数。
    """
    spans = need_human_spans(rows or [])
    by_reason: dict[str, int] = {}
    for span in spans:
        key = str(span.get("reason") or "unknown")
        by_reason[key] = by_reason.get(key, 0) + 1
    return {"units": int(stats.get("units", 0)),
            "resolved": int(stats.get("resolved", 0)),
            "still_unknown": len(spans),
            "need_human": len(spans),
            "need_human_lines": sum(s["line_end"] - s["line_start"] + 1 for s in spans),
            "by_reason": dict(sorted(by_reason.items())),
            "spans": spans}


def need_human_spans(rows: Iterable[Row]) -> list[Row]:
    """A11 中 `content_type=need_human` 的区间清单（含来源原因，供人工按组处理）。"""
    out: list[Row] = []
    for row in rows:
        if row.get("content_type") != ap.NEED_HUMAN:
            continue
        provenance = row.get("provenance") or {}
        out.append({"corpus_id": str(row.get("corpus_id")),
                    "line_start": int(row["line_start"]),
                    "line_end": int(row["line_end"]),
                    "reason": str(provenance.get("need_human_reason") or "unknown"),
                    "review_id": str(provenance.get("review_id") or "")})
    return sorted(out, key=lambda s: (s["corpus_id"], s["line_start"], s["line_end"]))


def guard_section(guard_rows: list[Row], *, harm_max: float = 0.05) -> dict[str, Any]:
    """④ 误伤统计：直接读 `review_guard` 台账。"""
    buckets: dict[str, list[int]] = {}
    invalid = harmful = 0
    for row in guard_rows:
        try:
            bad = eg.mismatched(row)
        except eg.ExitError:
            invalid += 1
            continue
        name = str(row.get("initial_content_type") or "unknown")
        item = buckets.setdefault(name, [0, 0])
        item[0] += 1
        item[1] += int(bad)
        harmful += int(bad)
    stats = ap.guard_stats(len(guard_rows) - invalid, harmful, harm_max=harm_max)
    stats["invalid"] = invalid
    stats["per_type"] = [{"type": name, "sampled": s, "harmful": h}
                         for name, (s, h) in sorted(buckets.items())]
    stats["no_body_no_type"] = []
    return stats


def expansion_section(body_rows: list[Row], *, targets: Iterable[str],
                      remaining_units: int) -> dict[str, Any]:
    """② 扩查闭环：触达类型 = ② 台账中落在 `EXPANSION_TARGETS` 的发现。"""
    wanted = set(targets)
    findings = [row for row in body_rows
                if str(row.get("final_content_type") or "") in wanted]
    triggers = sorted({str(row["final_content_type"]) for row in findings})
    rounds = ([{"round": 1, "types": triggers, "findings": len(findings)}]
              if triggers else [])
    closed = (not triggers) or remaining_units == 0
    return {"triggered_types": triggers, "rounds": rounds, "closed": closed,
            "review_status": "reviewed" if closed else "return"}


def risk_gate_section(decisions: Iterable[Row], *, line_count: int,
                      limit: float) -> dict[str, Any]:
    """双向门：分子 = body→非body 行数（含终审改判），分母 = ingest 行数。"""
    lines = sum(int(row["line_end"]) - int(row["line_start"]) + 1 for row in decisions
                if str(row.get("initial_content_type")) == "body"
                and row.get("final_content_type") not in (None, "body"))
    ratio = (lines / line_count) if line_count else 0.0
    return {"body_reclassify_ratio": ratio, "reclassified_lines": lines,
            "over_limit": ratio > limit}
