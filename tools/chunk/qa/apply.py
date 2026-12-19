#!/usr/bin/env python3
"""apply.py — ④ 放回：台账 → A11（纯函数 + 原子落盘，0012 §7.5/§7.7）。

三层职责：
  1. `synthesize_final`  阶段 1：用 `review_final` 覆盖一审 unsure 结论（不写 A11）；
  2. `apply_unknown_rows` / `apply_body_rows` / `apply_guard_rows`  阶段 2：按固定顺序改行；
  3. `apply_corpus`      单篇编排：指纹校验 → 合成 → 顺序放回 → 风险门 → 原子替换。

不变量：
  - 所有 stage 的 `blocks_sha256` 必须等于**同一份** A11 v0 快照（D-1）；
  - 变更行写 `provenance`，keep 行只写 `note`；
  - 区间切分统一「左段保留 / 中段新标签 / 右段保留」，相邻同构行合并。
"""
from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any, Iterable

from tools.chunk.qa.ledger import (
    APPLY_ORDER, STAGE_RANK, TIER_CONFIDENCE, make_review_id, validate_row,
)
from tools.chunk.qa.review_units import (
    FORBIDDEN_UNKNOWN_TARGETS, NEED_HUMAN, UNKNOWN_TYPE, validate_packet,
)

Row = dict[str, Any]

NOTE_PREFIX = {
    "review_unknown": "unknown_review",
    "review_body": "body_review",
    "review_final": "final_review",
    "review_guard": "guard_review",
}


class ApplyError(ValueError):
    """放回前置条件不满足（指纹/区间/覆盖率）。"""


# ---------------------------------------------------------------------------
# 通用行操作
# ---------------------------------------------------------------------------
def _merge_rows(rows: list[Row]) -> list[Row]:
    """相邻同构行合并（含 provenance）；不合并不同 note 的行（keep 与变更分离）。"""
    merged: list[Row] = []
    for row in rows:
        if merged:
            prev = merged[-1]
            same = all(prev.get(key) == row.get(key) for key in
                       ("corpus_id", "content_type", "rule_id", "decided_by",
                        "confidence", "note", "provenance"))
            if same and int(prev["line_end"]) + 1 == int(row["line_start"]):
                prev["line_end"] = row["line_end"]
                continue
        merged.append(dict(row))
    return merged


def _replace_span(rows: list[Row], start: int, end: int, factory) -> list[Row]:
    """把 [start,end] 与行集相交的部分交给 `factory(原行, lo, hi)` 重写。"""
    out: list[Row] = []
    for row in rows:
        lo_row, hi_row = int(row["line_start"]), int(row["line_end"])
        if hi_row < start or lo_row > end:
            out.append(row)
            continue
        lo, hi = max(start, lo_row), min(end, hi_row)
        if lo_row < lo:
            out.append({**row, "line_end": lo - 1})
        out.append(factory(row, lo, hi))
        if hi_row > hi:
            out.append({**row, "line_start": hi + 1})
    return out


def changed_row(row: Row, *, start: int, end: int, content_type: str, rule_id: str,
                confidence: float, note: str, decision: Row) -> Row:
    """构造「已变更」行：写 rule_id/decided_by/note 与 provenance。"""
    return {
        **row, "line_start": start, "line_end": end,
        "content_type": content_type, "rule_id": rule_id, "decided_by": "model",
        "confidence": confidence, "note": note,
        "provenance": {
            "ledger": str(decision["stage"]),
            "ledger_sha256": str(decision["ledger_sha256"]),
            "review_id": str(decision["review_id"]),
            "from_type": str(row["content_type"]),
            "to_type": content_type,
            **({"need_human_reason": str(decision["need_human_reason"])}
               if decision.get("need_human_reason") else {}),
        },
    }


def kept_row(row: Row, *, start: int, end: int, note: str) -> Row:
    """keep 行：不改类型、不写 provenance，只落痕并标记 decided_by=model。"""
    return {**row, "line_start": start, "line_end": end,
            "decided_by": "model", "note": note}


def _check_once(rows: list[Row], ledgers: dict[str, list[Row]], *,
                baseline_sha256: str, corpus_id: str) -> None:
    """放回前对内存中的原始行查一次：corpus、基准指针、行号。之后才改行。"""
    covered: set[int] = set()
    for row in rows:
        if str(row.get("corpus_id") or corpus_id) != corpus_id:
            continue
        covered.update(range(int(row["line_start"]), int(row["line_end"]) + 1))
    for stage in APPLY_ORDER:
        for decision in ledgers.get(stage) or []:
            if str(decision.get("corpus_id")) != corpus_id:
                raise ApplyError(f"corpus_id 不符：{decision.get('review_id')}")
            if str(decision.get("stage")) != stage:
                raise ApplyError(f"台账阶段不符：期望 {stage}，实际 {decision.get('stage')}")
            issues = validate_row(decision)
            if issues:
                raise ApplyError(f"台账不合法 {decision.get('review_id')}: {'; '.join(issues)}")
            if decision.get("blocks_sha256") != baseline_sha256:
                raise ApplyError(
                    f"fingerprint_mismatch：{decision['corpus_id']} {decision['review_id']}")
            start, end = int(decision["line_start"]), int(decision["line_end"])
            if any(n not in covered for n in range(start, end + 1)):
                raise ApplyError(f"区间不在基准 A11：{decision['review_id']} {start}-{end}")


def _target_in_packet(decision: Row, packets: list[Row]) -> None:
    """区间必须落在某个送审窗口内，否则丢弃（不静默扩大影响面）。"""
    start, end = int(decision["line_start"]), int(decision["line_end"])
    for packet in packets:
        if packet.get("corpus_id") != decision["corpus_id"]:
            continue
        for unit in packet.get("units") or []:
            if int(unit["line_start"]) <= start and end <= int(unit["line_end"]):
                return
    raise ApplyError(f"区间越界/未送审：{decision['review_id']} {start}-{end}")


def _overlaps(decisions: Iterable[Row]) -> None:
    ordered = sorted(decisions, key=lambda d: (int(d["line_start"]), int(d["line_end"])))
    for a, b in zip(ordered, ordered[1:]):
        if int(a["line_end"]) >= int(b["line_start"]):
            raise ApplyError(f"审核区间重叠：{a['review_id']} / {b['review_id']}")


# ---------------------------------------------------------------------------
# 阶段 2：三张台账的放回
# ---------------------------------------------------------------------------
def apply_unknown_rows(rows: list[Row], decisions: list[Row], packets: list[Row], *,
                       total_lines: int | None = None,
                       baseline_sha256: str) -> list[Row]:
    """②-1 结果放回：unknown 区间 → 具体类型。keep 与判成 body 留给终止规则。"""
    _check_once(rows, {"review_unknown": decisions}, baseline_sha256=baseline_sha256,
                corpus_id=str(decisions[0]["corpus_id"]) if decisions else "")
    _overlaps(decisions)
    for packet in packets:
        validate_packet(packet, total_lines=total_lines)
    out = [dict(r) for r in rows]
    for decision in sorted(decisions, key=lambda d: int(d["line_start"]), reverse=True):
        start, end = int(decision["line_start"]), int(decision["line_end"])
        _target_in_packet(decision, packets)
        target = decision["final_content_type"]
        if target is None or target == "body":
            note = f"{NOTE_PREFIX['review_unknown']}:keep:{decision['review_id']}"
            out = _replace_span(out, start, end, lambda row, lo, hi: (
                kept_row(row, start=lo, end=hi, note=note)
                if row["content_type"] == UNKNOWN_TYPE else
                {**row, "line_start": lo, "line_end": hi}))
            continue
        if target in FORBIDDEN_UNKNOWN_TARGETS:
            raise ApplyError(
                f"非法目标类型：{target!r}（不得为 body/blank/unknown/容器类型）")
        if decision["initial_content_type"] != UNKNOWN_TYPE:
            raise ApplyError(f"initial_content_type 必须为 {UNKNOWN_TYPE}")
        rule_id = "review_unknown"
        note = f"{NOTE_PREFIX['review_unknown']}:{decision['review_id']}"
        conf = TIER_CONFIDENCE[decision["confidence_tier"]]

        def factory(row: Row, lo: int, hi: int, *, _target=target, _rule=rule_id,
                    _note=note, _conf=conf, _d=decision) -> Row:
            if row["content_type"] != UNKNOWN_TYPE:
                return {**row, "line_start": lo, "line_end": hi}
            return changed_row(row, start=lo, end=hi, content_type=_target,
                               rule_id=_rule, confidence=_conf, note=_note, decision=_d)

        out = _replace_span(out, start, end, factory)
    return _merge_rows(out)


# ---------------------------------------------------------------------------
# 阶段 1：终审合成（不写 A11）
# ---------------------------------------------------------------------------
# 2026-10-30 F63：终审给不出非正文类型时不再回退成 `unknown_need_review`
# （那会让 ②-1 反复重审、形成永不收敛的回环），而是落**终态** `need_human`
# （不进 0005、不回 ②-1、不进 ④ 抽检），由报告按来源分组供人工裁决。
FALLBACK_TYPE = NEED_HUMAN
NEED_HUMAN_REASONS = ("final_unsure", "final_uncovered", "final_keep_on_unknown")


def _decision(row: Row) -> Row:
    """台账行 → 内部决策（字段扁平化，便于合成切分）。"""
    return {
        "review_id": row["review_id"], "corpus_id": row["corpus_id"],
        "stage": row["stage"], "line_start": int(row["line_start"]),
        "line_end": int(row["line_end"]),
        "initial_content_type": row["initial_content_type"],
        "final_content_type": row["final_content_type"],
        "confidence_tier": row["confidence_tier"],
        "ledger_sha256": row["ledger_sha256"],
    }


def _fallback(source: Row, *, line_start: int | None = None,
              line_end: int | None = None, reason: str = "final_unsure") -> Row:
    """终审没能给出非正文类型：该区间落 `need_human` 终态（人工裁决，不回 ②-1）。

    `reason` 三值（与报告 `final.by_reason` 同源）：
      - `final_unsure`           ③ 明确仍 unsure；
      - `final_uncovered`        终审没覆盖该区间（无匹配 / 只覆盖容器中段，左右剩余）；
      - `final_keep_on_unknown`  ③ 判 keep（意为"保留 body"），但一审来源是 unknown，通道无法表达 body。
    """
    start = int(source["line_start"]) if line_start is None else line_start
    end = int(source["line_end"]) if line_end is None else line_end
    review_id = str(source["review_id"])
    if (start, end) != (int(source["line_start"]), int(source["line_end"])):
        # 子区间回退：按新区间重算 id，避免同一容器切出的左右两段共用 id
        review_id = make_review_id(str(source["corpus_id"]), start, end,
                                   str(source["stage"]))
    return {
        **source, "review_id": review_id, "line_start": start, "line_end": end,
        "final_content_type": FALLBACK_TYPE,
        "need_human_reason": reason,
        "fallback": True,
    }


def synthesize_final(ledgers: dict[str, list[Row]],
                     finals: list[Row]) -> tuple[list[Row], dict[str, int]]:
    """⑤ 阶段 1：`review_final` 逐条覆盖同区间 `tier=unsure` 的一审结论。

    匹配顺序（spec §7.7）：精确匹配 → 子区间切三段 → 无匹配记 orphan。
    **终审给不出非正文类型的三种情形统一落 `need_human` 终态**（F63）：
    未被覆盖（`final_uncovered`）、仍 unsure（`final_unsure`）、
    对 unknown 一审行判 keep（`final_keep_on_unknown`）——不再回 `unknown_need_review`。
    """
    one_level: list[Row] = []
    for stage in ("review_unknown", "review_body"):
        one_level.extend(ledgers.get(stage) or [])
    one_level_decisions = [_decision(r) for r in one_level]
    decisions = list(one_level_decisions)
    unsure = [d for d in one_level_decisions if d["confidence_tier"] == "unsure"]
    stats = {"units": len(unsure), "resolved": 0, "still_unknown": 0,
             "orphan": 0, "cross_ledger": 0,
             **{name: 0 for name in NEED_HUMAN_REASONS}}
    consumed: set[str] = set()
    extra: list[Row] = []
    for final in sorted(finals, key=lambda r: (str(r["corpus_id"]), int(r["line_start"]))):
        incoming = _decision(final)
        span = (incoming["corpus_id"], incoming["line_start"], incoming["line_end"])
        exact = [u for u in unsure
                 if (u["corpus_id"], u["line_start"], u["line_end"]) == span]
        if exact:
            # 同一区间同时命中两张一审表：优先 review_body，另一条留痕
            exact.sort(key=lambda u: (STAGE_RANK[u["stage"]], u["review_id"]))
            if len(exact) > 1:
                stats["cross_ledger"] += 1
            consumed.add(exact[0]["review_id"])
            if incoming["confidence_tier"] == "unsure":
                extra.append(_fallback(incoming, reason="final_unsure"))
                stats["still_unknown"] += 1
                stats["final_unsure"] += 1
            elif (incoming["final_content_type"] is None
                  and incoming["initial_content_type"] == UNKNOWN_TYPE):
                # ③ 判 keep（"保留 body"）但一审来源是 unknown：通道禁 body，只能交人工。
                extra.append(_fallback(incoming, reason="final_keep_on_unknown"))
                stats["still_unknown"] += 1
                stats["final_keep_on_unknown"] += 1
            else:
                extra.append(incoming)
                stats["resolved"] += 1
            continue
        container = sorted(
            (u for u in unsure if u["corpus_id"] == incoming["corpus_id"]
             and u["line_start"] <= incoming["line_start"]
             and incoming["line_end"] <= u["line_end"]),
            key=lambda u: (u["line_end"] - u["line_start"], STAGE_RANK[u["stage"]]))
        if container:
            base = container[0]
            consumed.add(base["review_id"])
            for lo, hi in ((base["line_start"], incoming["line_start"] - 1),
                           (incoming["line_end"] + 1, base["line_end"])):
                if lo <= hi:
                    extra.append(_fallback(base, line_start=lo, line_end=hi,
                                           reason="final_uncovered"))
                    stats["still_unknown"] += 1
                    stats["final_uncovered"] += 1
            if incoming["confidence_tier"] == "unsure":
                extra.append(_fallback(incoming, reason="final_unsure"))
                stats["still_unknown"] += 1
                stats["final_unsure"] += 1
            elif (incoming["final_content_type"] is None
                  and incoming["initial_content_type"] == UNKNOWN_TYPE):
                extra.append(_fallback(incoming, reason="final_keep_on_unknown"))
                stats["still_unknown"] += 1
                stats["final_keep_on_unknown"] += 1
            else:
                extra.append(incoming)
                stats["resolved"] += 1
            continue
        stats["orphan"] += 1
    for candidate in unsure:
        if candidate["review_id"] not in consumed:
            extra.append(_fallback(candidate, reason="final_uncovered"))
            stats["still_unknown"] += 1
            stats["final_uncovered"] += 1
    # 未被终审覆盖的 unsure 已用 `_fallback` 重写一份（同区间同 id），原件必须从
    # kept 中剔除，否则同一 review_id 会出现两条决策、放回时报区间重叠。
    rewritten = {d["review_id"] for d in extra}
    kept = [d for d in decisions
            if d["review_id"] not in consumed and d["review_id"] not in rewritten]
    return kept + extra, stats


# ---------------------------------------------------------------------------
# 阶段 2 编排
# ---------------------------------------------------------------------------
def _matches(stage: str, row: Row, decision: Row) -> bool:
    ctype = row["content_type"]
    if stage == "review_unknown":
        return ctype == UNKNOWN_TYPE
    if stage == "review_body":
        return ctype == "body" and row["rule_id"] == "default"
    if stage == "review_guard":
        return ctype == decision["initial_content_type"] and ctype != "body"
    return ctype == decision["initial_content_type"] and ctype != "blank"


def _apply_one(rows: list[Row], decision: Row) -> list[Row]:
    stage = str(decision["stage"])
    start, end = int(decision["line_start"]), int(decision["line_end"])
    target = decision["final_content_type"]
    if target == NEED_HUMAN:
        # 幂等：该 review_id 已落 need_human 终态（二次复放/verify 重算）→ 不再重写
        for row in rows:
            if (row.get("content_type") == NEED_HUMAN
                    and (row.get("provenance") or {}).get("review_id")
                    == decision["review_id"]):
                return rows
    hit = False

    def factory(row: Row, lo: int, hi: int) -> Row:
        nonlocal hit
        if not _matches(stage, row, decision):
            return {**row, "line_start": lo, "line_end": hi}
        hit = True
        if target is None:
            note = f"{NOTE_PREFIX[stage]}:keep:{decision['review_id']}"
            return kept_row(row, start=lo, end=hi, note=note)
        note = f"{NOTE_PREFIX[stage]}:{decision['review_id']}"
        return changed_row(row, start=lo, end=hi, content_type=str(target),
                           rule_id=stage,
                           confidence=TIER_CONFIDENCE[decision["confidence_tier"]],
                           note=note, decision=decision)

    out = _replace_span(rows, start, end, factory)
    if not hit:
        raise ApplyError(f"区间越界/类型不符：{stage} {decision['review_id']} {start}-{end}")
    return out


def apply_decisions(rows: list[Row], decisions: list[Row]) -> list[Row]:
    """按 unknown → body → final 把决策写进 A11（内存）。guard 不放回。"""
    out = [dict(r) for r in rows]
    for stage in APPLY_ORDER:
        batch = sorted((d for d in decisions if d["stage"] == stage),
                       key=lambda d: (int(d["line_start"]), int(d["line_end"])),
                       reverse=True)
        _overlaps(batch)
        for decision in batch:
            if stage != "review_guard" and decision["final_content_type"] == "blank":
                raise ApplyError("blank 只能由规则初始化产出，不得作为放回目标")
            out = _apply_one(out, decision)
    return _merge_rows(out)


def apply_guard_rows(rows: list[Row], decisions: list[Row]) -> list[Row]:
    """guard 不放回。"""
    del rows, decisions
    raise ApplyError("review_guard 不放回")


# ---------------------------------------------------------------------------
# ④ 报告口径
# ---------------------------------------------------------------------------
def guard_missing_types(counts: dict[str, int]) -> list[str]:
    """无样本的非 body 类型（blank/table 不计）：报告 `no_body_no_type`。"""
    return sorted(name for name, count in counts.items()
                  if count == 0 and name not in {"blank", "table"})


def guard_stats(sampled: int, harmful: int, *, harm_max: float = 0.05) -> dict[str, Any]:
    """误伤率统计：只标记 `rule_fix_required`，不阻断放回。"""
    ratio = (harmful / sampled) if sampled else 0.0
    return {"sampled": sampled, "harmful": harmful, "harm_ratio": ratio,
            "rule_fix_required": ratio > harm_max}


# ---------------------------------------------------------------------------
# 单篇编排
# ---------------------------------------------------------------------------
def already_applied(rows: list[Row], decisions: Iterable[Row]) -> bool:
    """幂等判定：每条决策的目标行已带本次留痕（note 或 provenance 指向同一 review_id）。"""
    index = {(int(r["line_start"]), int(r["line_end"])): r for r in rows}
    for decision in decisions:
        span = (int(decision["line_start"]), int(decision["line_end"]))
        row = index.get(span)
        if row is None:
            return False
        if decision["final_content_type"] is None:
            expected = f"{NOTE_PREFIX[str(decision['stage'])]}:keep:{decision['review_id']}"
            if row.get("note") != expected:
                return False
        else:
            if row.get("content_type") != decision["final_content_type"]:
                return False
            if (row.get("provenance") or {}).get("review_id") != decision["review_id"]:
                return False
    return True


def _reclassified_lines(decisions: Iterable[Row]) -> int:
    """观测计数：`body → 非 body` 的行数。不再作为出门条件。"""
    total = 0
    for decision in decisions:
        if decision["initial_content_type"] != "body":
            continue
        target = decision["final_content_type"]
        if target is None or target == "body":
            continue
        total += int(decision["line_end"]) - int(decision["line_start"]) + 1
    return total


def _mark_unknown_keep(decisions: list[Row], stats: dict[str, int]) -> list[Row]:
    """unknown 通道的 keep，以及模型判成 body（通道不允许），记 need_human。"""
    marked: list[Row] = []
    for decision in decisions:
        if (decision.get("stage") == "review_unknown"
                and decision.get("final_content_type") in (None, "body")):
            marked.append({**decision, "final_content_type": NEED_HUMAN,
                           "need_human_reason": "final_keep_on_unknown"})
            stats["final_keep_on_unknown"] = stats.get("final_keep_on_unknown", 0) + 1
            stats["still_unknown"] = stats.get("still_unknown", 0) + 1
            continue
        marked.append(decision)
    return marked


def apply_corpus(rows: list[Row], ledgers: dict[str, list[Row]], *,
                 baseline_sha256: str, corpus_id: str, line_count: int,
                 risk_max: float = 0.15,
                 overrides: dict[str, float] | None = None) -> dict[str, Any]:
    """放回：只改 content_type / confidence / note / provenance。不算哈希。"""
    del risk_max, overrides
    import sys
    for stage in APPLY_ORDER:
        if not (ledgers.get(stage) or []):
            print(f"{stage} 该账本 0 行，放回跳过", file=sys.stderr)
    _check_once(rows, ledgers, baseline_sha256=baseline_sha256, corpus_id=corpus_id)
    decisions, final_stats = synthesize_final(ledgers, ledgers.get("review_final") or [])
    decisions = _mark_unknown_keep(decisions, final_stats)
    if already_applied(rows, decisions):
        return {"changed": False, "blocked_reason": None, "rows": rows,
                "final": final_stats, "reclassified_lines": 0, "ratio": 0.0}
    reclassified = _reclassified_lines(decisions)
    ratio = (reclassified / line_count) if line_count else 0.0
    new_rows = _merge_rows(apply_decisions(rows, decisions))
    return {"changed": new_rows != rows, "blocked_reason": None, "rows": new_rows,
            "final": final_stats, "reclassified_lines": reclassified, "ratio": ratio}


def apply_corpus_file(path: Path, ledgers: dict[str, list[Row]], *,
                      baseline_sha256: str, corpus_id: str, line_count: int,
                      risk_max: float = 0.15,
                      overrides: dict[str, float] | None = None) -> dict[str, Any]:
    """单篇放回（落盘）：先算后写，任何异常都不触碰目标文件。"""
    rows = read_rows(path)
    result = apply_corpus(rows, ledgers, baseline_sha256=baseline_sha256,
                          corpus_id=corpus_id, line_count=line_count,
                          risk_max=risk_max, overrides=overrides)
    if result["changed"] and result["blocked_reason"] is None:
        write_rows(path, result["rows"])
    return result


# ---------------------------------------------------------------------------
# 原子落盘
# ---------------------------------------------------------------------------
def write_rows(path: Path, rows: list[Row]) -> None:
    """原子写 A11：临时文件 + fsync + os.replace（单文件原子替换）。"""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    with tmp.open("w", encoding="utf-8", newline="\n") as handle:
        for row in rows:
            handle.write(json.dumps(row, ensure_ascii=False) + "\n")
        handle.flush()
        os.fsync(handle.fileno())
    os.replace(tmp, path)


def read_rows(path: Path) -> list[Row]:
    path = Path(path)
    if not path.exists():
        raise ApplyError(f"缺 A11：{path}")
    return [json.loads(line) for line in
            path.read_text(encoding="utf-8").splitlines() if line.strip()]
