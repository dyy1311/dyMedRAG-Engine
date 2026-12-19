#!/usr/bin/env python3
"""ledger.py — 四张审核台账的唯一契约与读写实现（0012 FR-14/§7.1）。

台账是审核者（模型）的一行一裁定：只记录「把哪个区间改成了什么、依据什么」，
不复制正文、不写 A11。四种 stage 共用同一行契约，用 `sample_kind` 区分 ② 的三路来源。

约定：
  - `final_content_type is None` 表示 keep（保留原类型，不重分类）；
  - `ledger_sha256` 是本行规范化哈希（排除自身字段），用于 A11 provenance 与
    `review_final.upstream_ledger_sha256` 的行级链；
  - 规范化：字段按 key 升序、`ensure_ascii=False`、`separators=(",", ":")`。
"""
from __future__ import annotations

import hashlib
import json
import os
import re
from pathlib import Path
from typing import Any, Iterable

from tools.corpus.field_contract import enum_values

Row = dict[str, Any]

# 放回顺序：unknown → body → final。guard 只作出门记录，不放回。
STAGES = ("review_unknown", "review_body", "review_final", "review_guard")
APPLY_ORDER = ("review_unknown", "review_body", "review_final")
# 阶段优先级（唯一事实源）：③ 合成时选上游、④ 放回时排序、② 选一审行都用它
STAGE_RANK = {"review_unknown": 0, "review_body": 1,
              "review_final": 2, "review_guard": 3}
TIERS = ("certain", "probable", "unsure")
# 2026-10-29：新增 `whole_body`（L5/L6 全 body 统一抽查，spec 0010 §6.9；L1/L4 不使用）
SAMPLE_KINDS = ("shorttext", "longtext", "whole_body", "expansion")

# 三档置信度 → A11 `confidence` 落值（离散档位，不用模型自报数值）
TIER_CONFIDENCE = {"certain": 1.0, "probable": 0.8, "unsure": 0.5}

ROW_KEYS = (
    "review_id", "corpus_id", "stage", "sample_kind", "line_start", "line_end",
    "initial_content_type", "final_content_type", "confidence_tier", "reason",
    "evidence_lines", "input_sha256", "blocks_sha256", "upstream_ledger_sha256",
    "ledger_sha256",
)

_HEX64 = re.compile(r"^[0-9a-f]{64}$")
_ID_PREFIX = {"review_unknown": "UR", "review_body": "BR",
              "review_final": "FR", "review_guard": "GR"}


class LedgerError(ValueError):
    """台账行或台账文件不满足契约。"""


def ledger_id(corpus_id: str, stage: str) -> str:
    """manifest 用台账标识：`{corpus_id}:{stage}`。"""
    return f"{corpus_id}:{stage}"


def ledger_filename(stem: str, stage: str) -> str:
    """单篇台账文件名（与 A11 同目录）：`{stem}.{stage}.jsonl`。"""
    if stage not in STAGES:
        raise LedgerError(f"未知台账阶段: {stage}")
    return f"{stem}.{stage}.jsonl"


def rows_sha256(rows: Iterable[Row]) -> str:
    """行序列哈希。不是文件字节锚点，不写入 blocks_sha256 / a11_sha256。"""
    payload = "".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows).encode("utf-8")
    return hashlib.sha256(payload).hexdigest()


def make_review_id(corpus_id: str, line_start: int, line_end: int, stage: str) -> str:
    """`{prefix}-{sha1(corpus_id:line_start:line_end)[:12]}`；同区间同阶段幂等。"""
    if stage not in _ID_PREFIX:
        raise LedgerError(f"未知台账阶段: {stage}")
    digest = hashlib.sha1(f"{corpus_id}:{line_start}:{line_end}".encode()).hexdigest()[:12]
    return f"{_ID_PREFIX[stage]}-{digest}"


def canonical(row: Row) -> str:
    """规范化 JSON：key 升序、紧凑分隔、保留非 ASCII。"""
    payload = {k: v for k, v in row.items() if k != "ledger_sha256"}
    return json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def row_sha256(row: Row) -> str:
    """本行规范化哈希（排除 `ledger_sha256` 自身）。"""
    return hashlib.sha256(canonical(row).encode("utf-8")).hexdigest()


def seal(row: Row) -> Row:
    """返回带 `ledger_sha256` 的新行（不改原 dict）。"""
    sealed = {k: v for k, v in row.items() if k != "ledger_sha256"}
    missing = [k for k in ROW_KEYS if k not in sealed and k != "ledger_sha256"]
    if missing:
        raise LedgerError(f"台账行缺字段: {', '.join(missing)}")
    sealed["ledger_sha256"] = row_sha256(sealed)
    return sealed


def validate_row(row: Row, *, sealed: bool = True) -> list[str]:
    """校验单行；返回问题列表（空表示合法）。

    `sealed=False` 用于「模型刚产出、尚未算哈希」的行。
    """
    issues: list[str] = []
    keys = set(row)
    expected = set(ROW_KEYS) if sealed else set(ROW_KEYS) - {"ledger_sha256"}
    if keys != expected:
        issues.append(f"字段集合不符: 缺 {sorted(expected - keys)} / 多 {sorted(keys - expected)}")
    stage = row.get("stage")
    if stage not in STAGES:
        issues.append(f"stage 非法: {stage!r}")
    kind = row.get("sample_kind")
    if stage == "review_body":
        if kind not in SAMPLE_KINDS:
            issues.append(f"sample_kind 非法: {kind!r}")
    elif kind is not None:
        issues.append(f"非 review_body 的 sample_kind 必须为 null: {kind!r}")

    start, end = row.get("line_start"), row.get("line_end")
    if not (isinstance(start, int) and isinstance(end, int) and 1 <= start <= end):
        issues.append(f"区间非法: {start!r}-{end!r}")
    types = set(enum_values("content_type"))
    initial, final = row.get("initial_content_type"), row.get("final_content_type")
    if initial not in types:
        issues.append(f"initial_content_type 非法: {initial!r}")
    if final is not None:
        if final not in types:
            issues.append(f"final_content_type 非法: {final!r}")
        elif final == initial:
            issues.append("final_content_type 与 initial_content_type 相同（keep 应为 null）")
        elif final in {"blank", "unknown_need_review", "need_human"}:
            issues.append(f"final_content_type 不得为中间态/终态占位: {final!r}")
    if row.get("confidence_tier") not in TIERS:
        issues.append(f"confidence_tier 非法: {row.get('confidence_tier')!r}")

    reason = row.get("reason")
    if not isinstance(reason, str) or not reason.strip():
        issues.append("reason 不得为空")
    elif len(reason) > 300:
        issues.append("reason 超过 300 字")

    evidence = row.get("evidence_lines")
    if not isinstance(evidence, list) or not evidence:
        issues.append("evidence_lines 必须为非空列表")
    elif isinstance(start, int) and isinstance(end, int) and any(
            not isinstance(n, int) or not start <= n <= end for n in evidence):
        issues.append("evidence_lines 必须位于判定区间内")

    for key in ("input_sha256", "blocks_sha256"):
        value = row.get(key)
        if not isinstance(value, str) or not _HEX64.match(value):
            issues.append(f"{key} 必须是 sha256（64 位小写 hex）")
    upstream = row.get("upstream_ledger_sha256")
    if upstream is not None and (not isinstance(upstream, str) or not _HEX64.match(upstream)):
        issues.append("upstream_ledger_sha256 必须为 null 或 sha256")

    if sealed:
        digest = row.get("ledger_sha256")
        if not isinstance(digest, str) or not _HEX64.match(digest):
            issues.append("ledger_sha256 必须是 sha256（64 位小写 hex）")
        elif digest != row_sha256(row):
            issues.append("ledger_sha256 与规范化重算不一致")
    return issues


def sort_rows(rows: Iterable[Row]) -> list[Row]:
    """固定排序：corpus → 区间 → stage；保证同输入逐字节一致。"""
    order = {stage: i for i, stage in enumerate(STAGES)}
    return sorted(rows, key=lambda r: (str(r.get("corpus_id", "")),
                                       int(r.get("line_start", 0)),
                                       int(r.get("line_end", 0)),
                                       order.get(str(r.get("stage")), 99)))


def read_ledger(path: Path) -> list[Row]:
    """读台账；文件不存在返回空表。解析失败抛 LedgerError。"""
    path = Path(path)
    if not path.exists():
        return []
    rows: list[Row] = []
    for lineno, line in enumerate(path.read_text(encoding="utf-8").splitlines(), start=1):
        if not line.strip():
            continue
        try:
            rows.append(json.loads(line))
        except json.JSONDecodeError as exc:
            raise LedgerError(f"台账非法 JSON: {path}:{lineno} ({exc})") from exc
    return rows


def write_ledger(path: Path, rows: Iterable[Row]) -> None:
    """原子写台账：排序 + 逐行规范化；同输入逐字节一致。"""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    with tmp.open("w", encoding="utf-8", newline="\n") as handle:
        for row in sort_rows(rows):
            handle.write(json.dumps(row, ensure_ascii=False) + "\n")
        handle.flush()
        os.fsync(handle.fileno())
    os.replace(tmp, path)


def validate_ledger(rows: list[Row]) -> None:
    """整表校验：逐行契约 + review_id 唯一 + 区间不重叠（同 corpus/stage）。

    blank 行的 line_start/line_end 是空行凸包，不参与重叠判定。
    """
    seen_ids: set[str] = set()
    spans: dict[tuple[str, str], list[tuple[int, int]]] = {}
    for index, row in enumerate(rows, start=1):
        issues = validate_row(row)
        if issues:
            raise LedgerError(f"第 {index} 行台账不合法: {'; '.join(issues)}")
        rid = row["review_id"]
        if rid in seen_ids:
            raise LedgerError(f"重复 review_id: {rid}")
        seen_ids.add(rid)
        if row.get("initial_content_type") == "blank":
            continue
        spans.setdefault((row["corpus_id"], row["stage"]), []).append(
            (int(row["line_start"]), int(row["line_end"])))
    for key, items in spans.items():
        ordered = sorted(items)
        for a, b in zip(ordered, ordered[1:]):
            if a[1] >= b[0]:
                raise LedgerError(f"台账区间重叠: {key[0]} {key[1]} {a}-{b}")
