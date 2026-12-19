#!/usr/bin/env python3
"""review_units.py — 审核单元、抽样与送审包的纯函数（0012 §7.5/§7.6）。

三种来源共用同一套「单元」概念：
  - `review_units`  body/default 块内的连续非空段（区间只含非空行，空行是硬边界）；
  - `unknown_units` unknown_need_review 的连续行区间（②-1 区间分类的输入）；
  - `guard_units`   非 body 块的类型抽检单元（④ 误伤质检的输入）。

本模块不读盘、不调模型、不改 A11：输入行文本 + A11 行，输出送审包或台账行种子。
"""
from __future__ import annotations

import hashlib
from dataclasses import dataclass
from typing import Any, Iterable

from tools.chunk.qa.ledger import STAGE_RANK, make_review_id
from tools.corpus.clean.text_patterns import in_parallel_terms

Row = dict[str, Any]

BODY_TYPES = ("body", "table")     # 0005 只消费这两类
REVIEW_POOL_RULE = "default"       # 正文审核池唯一入口（spec §4）
UNKNOWN_TYPE = "unknown_need_review"
NEED_HUMAN = "need_human"          # 终态：模型给不出非正文类型，交人工裁决

# 不可作为 unknown 重分类目标：body 会破坏「人工排除非核心正文」意图；
# container/administrative/package_label 属 L2 容器语义；blank/unknown 是占位与中间态。
FORBIDDEN_UNKNOWN_TARGETS = frozenset({
    "body", "blank", "unknown_need_review", "need_human",
    "container", "administrative", "package_label"})

# ④ 误伤质检排除的类型：blank 无正文语义，table 由 R-7 原子块产生（0005 直接消费），
# need_human 是人工裁决终态（④ 只允许改回 body，会把终态冲掉）。
GUARD_EXCLUDED_TYPES = frozenset({"body", "blank", "table", "need_human"})


class UnitError(ValueError):
    """审核单元或送审包不合法。"""


@dataclass(frozen=True)
class Unit:
    """一个审核单元（1-based 闭区间，只含非空行）。"""

    line_start: int
    line_end: int
    chars: int

    @property
    def span(self) -> tuple[int, int]:
        return self.line_start, self.line_end


# ---------------------------------------------------------------------------
# 单元切分
# ---------------------------------------------------------------------------
def review_units(lines: list[str], rows: Iterable[Row]) -> list[Unit]:
    """正文池：`content_type=body and rule_id=default` 块内的连续非空段。"""
    units: list[Unit] = []
    for row in rows:
        if row.get("content_type") != "body" or row.get("rule_id") != REVIEW_POOL_RULE:
            continue
        start: int | None = None
        for line_no in range(int(row["line_start"]), int(row["line_end"]) + 1):
            if lines[line_no - 1].strip():
                if start is None:
                    start = line_no
            elif start is not None:
                units.append(_unit(lines, start, line_no - 1))
                start = None
        if start is not None:
            units.append(_unit(lines, start, int(row["line_end"])))
    return units


def _unit(lines: list[str], start: int, end: int) -> Unit:
    return Unit(start, end, len("\n".join(lines[start - 1:end])))


def unknown_rows(rows: Iterable[Row]) -> list[Row]:
    """仍可送审的 unknown 行：类型为中间态且未被 ② 裁定过。"""
    return [r for r in rows
            if r.get("content_type") == UNKNOWN_TYPE
            and r.get("rule_id") in {REVIEW_POOL_RULE, "human_exclude"}]


def unknown_units(rows: Iterable[Row]) -> list[tuple[int, int]]:
    """unknown_need_review 的连续行区间（1-based 闭区间）。"""
    spans: list[tuple[int, int]] = []
    for row in rows:
        if row.get("content_type") != UNKNOWN_TYPE:
            continue
        start, end = int(row["line_start"]), int(row["line_end"])
        if spans and spans[-1][1] + 1 == start:
            spans[-1] = (spans[-1][0], end)
        else:
            spans.append((start, end))
    return spans


def region_of(unit: Unit, total_lines: int) -> str:
    """按单元中点把作品切成 front / middle / back（长单元分层抽样的依据）。"""
    middle = (unit.line_start + unit.line_end) / 2
    if middle <= total_lines / 3:
        return "front"
    if middle > total_lines * 2 / 3:
        return "back"
    return "middle"


# ---------------------------------------------------------------------------
# 抽样
# ---------------------------------------------------------------------------
def select_shorttext(units: Iterable[Unit], *, cfg: dict[str, Any]) -> list[Unit]:
    """`chars <= shorttext_max_chars` 的单元全量送审。"""
    limit = int(cfg["shorttext_max_chars"])
    return [u for u in units if u.chars <= limit]


def select_longtext(units: Iterable[Unit], *, lines: list[str],
                    cfg: dict[str, Any]) -> list[Unit]:
    """`chars > shorttext_max_chars` 的单元：每作品前/中/后各取 N 个（确定性等距）。"""
    limit = int(cfg["shorttext_max_chars"])
    per_region = int(cfg["longtext_per_region"])
    total = len(lines)
    buckets: dict[str, list[Unit]] = {"front": [], "middle": [], "back": []}
    for unit in units:
        if unit.chars > limit:
            buckets[region_of(unit, total)].append(unit)
    picked: list[Unit] = []
    for name in ("front", "middle", "back"):
        pool = buckets[name]
        if not pool:
            continue
        if len(pool) <= per_region:
            picked.extend(pool)
            continue
        # 等距抽样：首尾都覆盖，避免只看前半部
        span = (len(pool) - 1) / (per_region - 1) if per_region > 1 else 0
        picked.extend(pool[round(i * span)] for i in range(per_region))
    return sorted(picked, key=lambda u: u.span)


def guard_plan(rows: Iterable[Row], *, cfg: dict[str, Any],
               reclassified: Iterable[tuple[int, int]] = ()) -> tuple[
                   list[tuple[str, int, int]], dict[str, int]]:
    """④ 分层抽检：每非 body 类型等距抽 N 个块。

    排除 `blank`/`table`（无正文语义 / 0005 直接消费）与已被 ② 改判的区间，
    避免同一区间被重复判定。返回 ([(类型, start, end)], {类型: 可用样本数})。
    """
    per_type = int(cfg["guard_per_type"])
    blocked = list(reclassified)
    buckets: dict[str, list[tuple[int, int]]] = {}
    counts: dict[str, int] = {}
    for row in rows:
        ctype = str(row.get("content_type"))
        if ctype in GUARD_EXCLUDED_TYPES:
            continue
        start, end = int(row["line_start"]), int(row["line_end"])
        if any(start <= b_end and end >= b_start for b_start, b_end in blocked):
            counts.setdefault(ctype, 0)
            continue
        buckets.setdefault(ctype, []).append((start, end))
    for ctype, pool in buckets.items():
        counts[ctype] = len(pool)
    picked: list[tuple[str, int, int]] = []
    for ctype in sorted(buckets):
        pool = buckets[ctype]
        if len(pool) <= per_type:
            chosen = pool
        else:
            span = (len(pool) - 1) / (per_type - 1) if per_type > 1 else 0
            chosen = [pool[round(i * span)] for i in range(per_type)]
        picked.extend((ctype, s, e) for s, e in chosen)
    return picked, counts


def select_unsure(ledgers: dict[str, Iterable[Row]]) -> list[Row]:
    """③ 终审输入：一审两表中 `confidence_tier == "unsure"` 的条目。"""
    out: list[Row] = []
    for stage in ("review_unknown", "review_body"):
        out.extend(r for r in ledgers.get(stage, [])
                   if r.get("confidence_tier") == "unsure")
    return sorted(out, key=lambda r: (str(r["corpus_id"]), int(r["line_start"]),
                                      int(r["line_end"])))


def _initial_content_type(first_pass: Iterable[Row], unit: Unit,
                          rows: Iterable[Row]) -> str:
    """终审单元的初始类型：优先一审行（精确 → 包含），再回退 A11 精确行，最后 body。

    A11 块常比 unsure 区间大（块内再切单元），此时按 A11 精确匹配会误回落 body，
    导致放回阶段 `initial_content_type` 不符而拒绝整篇。
    """
    exact = [r for r in first_pass
             if (int(r["line_start"]), int(r["line_end"])) == unit.span]
    for row in exact:
        return str(row["initial_content_type"])
    for row in first_pass:
        if int(row["line_start"]) <= unit.line_start and int(row["line_end"]) >= unit.line_end:
            return str(row["initial_content_type"])
    for row in rows:
        if (int(row["line_start"]), int(row["line_end"])) == unit.span:
            return str(row["content_type"])
    return "body"


def _upstream_sha(first_pass: list[Row], unit: Unit) -> str | None:
    """终审单元覆盖的一审行哈希：精确匹配（同 synthesized 选择规则）→ 最小区间容器。"""
    exact = [r for r in first_pass
             if (int(r["line_start"]), int(r["line_end"])) == unit.span]
    if exact:
        exact.sort(key=lambda r: (STAGE_RANK.get(str(r["stage"]), 9),
                                  str(r["review_id"])))
        return str(exact[0].get("ledger_sha256") or "") or None
    containers = [r for r in first_pass
                  if int(r["line_start"]) <= unit.line_start
                  and unit.line_end <= int(r["line_end"])]
    if not containers:
        return None
    containers.sort(key=lambda r: (int(r["line_end"]) - int(r["line_start"]),
                                   STAGE_RANK.get(str(r["stage"]), 9)))
    return str(containers[0].get("ledger_sha256") or "") or None


def plan_final_packets(*, lines: list[str], rows: list[Row], units: Iterable[Row],
                       cfg: dict[str, Any], corpus_id: str, group: str,
                       source_path: str, input_sha256: str,
                       baseline_sha256: str) -> list[Row]:
    """③ 送审包：unsure 条目逐条成包（区间级，附一审结论作为对照）。"""
    context = int(cfg.get("context_lines", 2))
    sha = baseline_sha256
    packets: list[Row] = []
    ordered = sorted(units, key=lambda r: (int(r["line_start"]), int(r["line_end"])))
    for batch in batch_units([Unit(int(r["line_start"]), int(r["line_end"]),
                                   len("\n".join(lines[int(r["line_start"]) - 1:
                                                     int(r["line_end"])])))
                              for r in ordered],
                             min_units=1, max_units=3, max_chars=8000):
        first, last = batch[0].line_start, batch[-1].line_end
        digest = hashlib.sha1(f"{corpus_id}:final:{first}:{last}".encode()).hexdigest()[:12]
        packets.append({
            "packet_id": f"FP-{digest}", "corpus_id": corpus_id, "group": group,
            "source_path": source_path, "stage": "review_final",
            "input_sha256": input_sha256, "blocks_sha256": sha,
            "units": [{
                "review_id": make_review_id(corpus_id, u.line_start, u.line_end,
                                            "review_final"),
                "line_start": u.line_start, "line_end": u.line_end,
                "initial_content_type": _initial_content_type(ordered, u, rows),
                "upstream_ledger_sha256": _upstream_sha(ordered, u),
                "parallel_term": (group.startswith(("l1_", "l4_")) and u.line_start == u.line_end
                                  and in_parallel_terms(lines, u.line_start - 1)),
                "content": "\n".join(lines[u.line_start - 1:u.line_end]),
                "context_before": "\n".join(
                    lines[max(0, u.line_start - 1 - context):u.line_start - 1]),
                "context_after": "\n".join(
                    lines[u.line_end:min(len(lines), u.line_end + context)]),
                "first_pass": [{"review_id": r["review_id"],
                                "initial_content_type": r["initial_content_type"],
                                "final_content_type": r["final_content_type"],
                                "confidence_tier": r["confidence_tier"],
                                "ledger_sha256": r.get("ledger_sha256"),
                                "reason": r.get("reason", "")}
                               for r in ordered if int(r["line_start"]) == u.line_start
                               and int(r["line_end"]) == u.line_end],
            } for u in batch],
        })
    return packets


def plan_guard_packets(*, lines: list[str], rows: list[Row], cfg: dict[str, Any],
                       corpus_id: str, group: str, source_path: str,
                       input_sha256: str, baseline_sha256: str,
                       reclassified: Iterable[tuple[int, int]] = ()
                       ) -> list[Row]:
    """④ 送审包：把抽检块逐条成包，附原文与上下文。"""
    context = int(cfg.get("context_lines", 2))
    sha = baseline_sha256
    picked, _ = guard_plan(rows, cfg=cfg, reclassified=reclassified)
    packets: list[Row] = []
    for batch in batch_units([Unit(s, e, len("\n".join(lines[s - 1:e])))
                              for _, s, e in picked],
                             min_units=1, max_units=5, max_chars=8000):
        first, last = batch[0].line_start, batch[-1].line_end
        digest = hashlib.sha1(f"{corpus_id}:guard:{first}:{last}".encode()).hexdigest()[:12]
        packets.append({
            "packet_id": f"GP-{digest}", "corpus_id": corpus_id, "group": group,
            "source_path": source_path, "stage": "review_guard",
            "input_sha256": input_sha256, "blocks_sha256": sha,
            "units": [{
                "review_id": make_review_id(corpus_id, u.line_start, u.line_end,
                                            "review_guard"),
                "line_start": u.line_start, "line_end": u.line_end,
                "initial_content_type": next(
                    (r["content_type"] for r in rows
                     if int(r["line_start"]) == u.line_start
                     and int(r["line_end"]) == u.line_end), "body"),
                "content": "\n".join(lines[u.line_start - 1:u.line_end]),
                "context_before": "\n".join(
                    lines[max(0, u.line_start - 1 - context):u.line_start - 1]),
                "context_after": "\n".join(
                    lines[u.line_end:min(len(lines), u.line_end + context)]),
                "current_content_type": next(
                    (r["content_type"] for r in rows
                     if int(r["line_start"]) == u.line_start
                     and int(r["line_end"]) == u.line_end), None),
            } for u in batch],
        })
    return packets


# ---------------------------------------------------------------------------
# 送审包
# ---------------------------------------------------------------------------
def batch_units(units: Iterable[Unit], *, min_units: int, max_units: int,
                max_chars: int) -> list[list[Unit]]:
    """把单元按顺序装包：每包 `<= max_units` 段且 `<= max_chars` 字符。

    短单元按「同 corpus 邻近 8–16 段一包」；超过上限即切包，不足 `min_units`
    只可能出现在末尾或长单元场景（不强行补足）。
    """
    ordered = sorted(units, key=lambda u: u.span)
    packets: list[list[Unit]] = []
    current: list[Unit] = []
    size = 0
    for unit in ordered:
        if current and (len(current) >= max_units or size + unit.chars > max_chars):
            packets.append(current)
            current, size = [], 0
        current.append(unit)
        size += unit.chars
    if current:
        packets.append(current)
    return packets


def plan_review_packets(*, lines: list[str], rows: list[Row], units: Iterable[Unit],
                        sample_kind: str, cfg: dict[str, Any],
                        corpus_id: str, group: str, source_path: str,
                        input_sha256: str, baseline_sha256: str,
                        max_chars: int = 4000) -> list[Row]:
    """生成 `review_body` 送审包（一个包 = 若干单元，供批量判定）。"""
    context = int(cfg.get("context_lines", 2))
    batches = batch_units(units, min_units=int(cfg.get("batch_units_min", 8)),
                          max_units=int(cfg.get("batch_units_max", 16)),
                          max_chars=max_chars)
    sha = baseline_sha256
    packets: list[Row] = []
    for batch in batches:
        first, last = batch[0].line_start, batch[-1].line_end
        digest = hashlib.sha1(
            f"{corpus_id}:{sample_kind}:{first}:{last}".encode()).hexdigest()[:12]
        packets.append({
            "packet_id": f"BP-{digest}",
            "corpus_id": corpus_id, "group": group, "source_path": source_path,
            "stage": "review_body", "sample_kind": sample_kind,
            "input_sha256": input_sha256, "blocks_sha256": sha,
            "units": [{
                "review_id": make_review_id(corpus_id, u.line_start, u.line_end, "review_body"),
                "line_start": u.line_start, "line_end": u.line_end,
                "initial_content_type": "body",
                "parallel_term": (group.startswith(("l1_", "l4_")) and u.line_start == u.line_end
                                  and in_parallel_terms(lines, u.line_start - 1)),
                "content": "\n".join(lines[u.line_start - 1:u.line_end]),
                "context_before": "\n".join(
                    lines[max(0, u.line_start - 1 - context):u.line_start - 1]),
                "context_after": "\n".join(
                    lines[u.line_end:min(len(lines), u.line_end + context)]),
            } for u in batch],
        })
    return packets


def validate_packet(packet: Row, *, total_lines: int | None = None) -> None:
    """送审包校验：单元非空、区间升序不重叠、行号在文内、review_id 唯一。"""
    units = packet.get("units")
    if not isinstance(units, list) or not units:
        raise UnitError("送审包必须包含至少一个单元")
    seen: set[str] = set()
    previous_end = 0
    for index, unit in enumerate(units, start=1):
        start, end = int(unit["line_start"]), int(unit["line_end"])
        if start > end:
            raise UnitError(f"第 {index} 个单元区间倒序: {start}-{end}")
        if start <= previous_end:
            raise UnitError(f"第 {index} 个单元与前序单元重叠: {start}-{end}")
        previous_end = end
        if total_lines is not None and end > total_lines:
            raise UnitError(f"第 {index} 个单元越界: {end} > {total_lines}")
        rid = str(unit.get("review_id", ""))
        if not rid or rid in seen:
            raise UnitError(f"第 {index} 个单元 review_id 缺失或重复: {rid!r}")
        seen.add(rid)
        if not str(unit.get("content") or "").strip():
            raise UnitError(f"第 {index} 个单元内容为空: {rid}")


def build_unknown_packets(*, lines: list[str], rows: list[Row], cfg: dict[str, Any],
                          corpus_id: str, group: str, source_path: str,
                          input_sha256: str, baseline_sha256: str) -> list[Row]:
    """②-1 送审窗口：unknown 区间按字符上限切窗，附行号视图与上下文。

    窗口可跨小间隔聚类（`unknown_join_gap`），但编号视图只给 unknown 行，
    模型只能对看到的行号给区间。
    """
    limit = int(cfg.get("unknown_max_window_chars", 6000))
    context = int(cfg.get("unknown_context_lines", 2))
    gap = int(cfg.get("unknown_join_gap", 3))
    sha = baseline_sha256
    unknown_lines = sorted({n for row in unknown_rows(rows)
                            for n in range(int(row["line_start"]), int(row["line_end"]) + 1)})
    if not unknown_lines:
        return []
    clusters: list[tuple[int, int]] = []
    for start, end in unknown_units(rows):
        if clusters and start - clusters[-1][1] - 1 <= gap:
            clusters[-1] = (clusters[-1][0], end)
        else:
            clusters.append((start, end))
    packets: list[Row] = []
    for cluster_start, cluster_end in clusters:
        window_lines = [n for n in unknown_lines if cluster_start <= n <= cluster_end]
        windows: list[list[int]] = []
        current: list[int] = []
        size = 0
        for line_no in window_lines:
            cost = len(lines[line_no - 1]) + 1
            if current and size + cost > limit:
                windows.append(current)
                current, size = [], 0
            current.append(line_no)
            size += cost
        if current:
            windows.append(current)
        for index, window in enumerate(windows):
            start, end = window[0], window[-1]
            digest = hashlib.sha1(f"{corpus_id}:{start}:{end}".encode()).hexdigest()[:12]
            before = "\n".join(lines[max(0, start - 1 - context):start - 1])
            after = "\n".join(lines[end:end + context])
            packets.append({
                "packet_id": f"UP-{digest}", "corpus_id": corpus_id, "group": group,
                "source_path": source_path, "stage": "review_unknown",
                "window_index": index, "windows_total": len(windows),
                "input_sha256": input_sha256, "blocks_sha256": sha,
                "context_before": (before + "\n") if before else "",
                "context_after": (after + "\n") if after else "",
                "units": [{
                    "review_id": make_review_id(corpus_id, start, end, "review_unknown"),
                    "line_start": start, "line_end": end,
                    "initial_content_type": UNKNOWN_TYPE,
                    "unknown_lines": window,
                    "content": "\n".join(lines[n - 1] for n in window),
                    "content_numbered": "\n".join(
                        f"{n:0{len(str(max(1, len(lines))))}d} | {lines[n - 1]}" for n in window),
                }],
            })
    return packets


# ---------------------------------------------------------------------------
# ②-4 同类扩查（不新开表，仍写 review_body + sample_kind=expansion）
# ---------------------------------------------------------------------------
def _ngrams(text: str, n: int = 3) -> set[str]:
    compact = "".join(text.split())
    if len(compact) <= n:
        return {compact} if compact else set()
    return {compact[i:i + n] for i in range(len(compact) - n + 1)}


def expansion_triggers(ledger_rows: Iterable[Row], *, cfg: dict[str, Any]) -> set[str]:
    """② 台账里 `final_content_type ∈ expansion_targets` 的发现类型（keep 不触发）。"""
    targets = set(cfg["expansion_targets"])
    return {str(row["final_content_type"]) for row in ledger_rows
            if row.get("final_content_type") in targets}


def rank_expansion_candidates(*, lines: list[str], rows: list[Row],
                              reviewed: Iterable[tuple[int, int]],
                              positive_text: str, per_work: int,
                              pool_limit: int) -> list[Unit]:
    """同 corpus 未审正文单元按「字符 n-gram 相似度 + 位置邻近」排序取 top-K。"""
    import heapq

    taken = set(reviewed)
    base = _ngrams(positive_text)
    anchor = None
    pool: list[Unit] = []
    for unit in review_units(lines, rows):
        if unit.span in taken:
            continue
        pool.append(unit)
        if len(pool) >= pool_limit:
            break
    if not pool:
        return []
    anchor = pool[0].line_start if anchor is None else anchor
    total = max(1, len(lines))
    scored: list[tuple[float, Unit]] = []
    for unit in pool:
        grams = _ngrams("\n".join(lines[unit.line_start - 1:unit.line_end]))
        union = base | grams
        similarity = (len(base & grams) / len(union)) if union else 0.0
        proximity = 1.0 - min(1.0, abs(unit.line_start - anchor) / total)
        scored.append((similarity + 0.3 * proximity, unit))
    top = heapq.nlargest(per_work, scored, key=lambda item: item[0])
    return sorted((unit for _, unit in top), key=lambda u: u.span)


def plan_expansion_packets(*, lines: list[str], rows: list[Row], cfg: dict[str, Any],
                           corpus_id: str, group: str, source_path: str,
                           input_sha256: str, baseline_sha256: str,
                           targets: Iterable[str],
                           reviewed: Iterable[tuple[int, int]],
                           positive_sample: Row | None) -> list[Row]:
    """扩查送审包：每个触达类型各召回 top-K，仍按体量装包（≤3 段/包）。"""
    wanted = sorted(set(targets))
    if not wanted:
        return []
    taken = set(reviewed)
    pos_text = ""
    if positive_sample:
        pos_text = "\n".join(lines[int(positive_sample["line_start"]) - 1:
                                   int(positive_sample["line_end"])])
    packets: list[Row] = []
    for target in wanted:
        units = rank_expansion_candidates(
            lines=lines, rows=rows, reviewed=taken, positive_text=pos_text,
            per_work=int(cfg["expansion_per_work"]),
            pool_limit=int(cfg.get("expansion_pool_limit", 5000)))
        for batch in batch_units(units, min_units=1, max_units=3, max_chars=8000):
            built = plan_review_packets(
                lines=lines, rows=rows, units=batch, sample_kind="expansion",
                cfg=cfg, corpus_id=corpus_id, group=group, source_path=source_path,
                input_sha256=input_sha256, baseline_sha256=baseline_sha256,
                max_chars=8000)
            for packet in built:
                packet["target_type"] = target
            packets.extend(built)
            taken |= {u.span for u in batch}
    return packets


def run_expansion(*, lines: list[str], rows: list[Row], cfg: dict[str, Any],
                  corpus_id: str, group: str, source_path: str, input_sha256: str,
                  baseline_sha256: str, trigger_types: Iterable[str],
                  reviewed: Iterable[tuple[int, int]],
                  positive_sample: Row | None, review) -> tuple[list[Row], dict[str, Any]]:
    """扩查闭环：递归 ≤`expansion_max_rounds`，每轮只召回上一轮新发现类型。

    `review(packets) -> list[Row]` 是审阅器边界（真实实现走模型，测试可脚本化）。
    `closed=true` 当且仅当最后一轮所有触达类型 `findings=0`。
    """
    targets = set(cfg["expansion_targets"])
    max_rounds = int(cfg["expansion_max_rounds"])
    current = set(trigger_types) & targets
    seen_types = set(trigger_types)
    taken = set(reviewed)
    ledger: list[Row] = []
    rounds: list[Row] = []
    for rnd in range(1, max_rounds + 1):
        if not current:
            break
        next_types: set[str] = set()
        for target in sorted(current):
            packets = plan_expansion_packets(
                lines=lines, rows=rows, cfg=cfg, corpus_id=corpus_id, group=group,
                source_path=source_path, input_sha256=input_sha256,
                baseline_sha256=baseline_sha256,
                targets={target}, reviewed=taken, positive_sample=positive_sample)
            candidates = sum(len(p["units"]) for p in packets)
            decisions = review(packets) if packets else []
            findings = 0
            for decision in decisions:
                ledger.append(decision)
                taken.add((int(decision["line_start"]), int(decision["line_end"])))
                final = decision.get("final_content_type")
                if final in targets:
                    findings += 1
                    next_types.add(str(final))
            rounds.append({"round": rnd, "type": target, "candidates": candidates,
                           "reviewed": len(decisions), "findings": findings})
        current = next_types - seen_types
        seen_types |= next_types
    if not rounds:
        return ledger, {"triggered_types": sorted(trigger_types), "rounds": [],
                        "closed": True, "review_status": "reviewed"}
    last = max(entry["round"] for entry in rounds)
    closed = all(entry["findings"] == 0 for entry in rounds if entry["round"] == last)
    return ledger, {"triggered_types": sorted(trigger_types), "rounds": rounds,
                    "closed": closed,
                    "review_status": "reviewed" if closed else "return"}
