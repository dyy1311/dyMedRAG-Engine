#!/usr/bin/env python3
"""migrate_need_human.py — 一次性数据迁移（2026-10-30 F63）。

背景：旧实现把「终审给不出非正文类型」的区间写回 `unknown_need_review`，于是
②-1 会一轮轮重审同一批行（永不收敛）。F63 起该状态改为**终态** `need_human`
（不进 0005、不回 ②-1、不进 ④ 抽检），由报告 `final.spans` 按来源分组交人工裁决。

本工具把磁盘上**已经审过**的 `unknown_need_review` 行改写成 `need_human`：

| 判据（同区间 `review_final` 行） | `need_human_reason` |
|---|---|
| `confidence_tier == "unsure"` | `final_unsure` |
| `final_content_type is None`（③ 判 keep=保留 body，但一审来源是 unknown） | `final_keep_on_unknown` |
| 无 `review_final` 行（终审没覆盖；含只覆盖容器中段的左右剩余） | `final_uncovered` |

**没有审过痕迹的行（无 ③ 行、也无 ②-1 行）保持 `unknown_need_review` 不变**——
它们仍属于「① 兜底、尚未审」的待审态，由 ②-1 一次性分类。

只改 A11 的类型/`rule_id`/`note`/`provenance`，不复制正文、不动台账；幂等。
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT))

from tools.chunk import config as cc  # noqa: E402
from tools.chunk import scope as chunk_scope  # noqa: E402
from tools.chunk.manifest import store  # noqa: E402
from tools.chunk.qa import apply as ap  # noqa: E402
from tools.chunk.qa import ledger as lg  # noqa: E402
from tools.chunk.qa import pipeline as pl  # noqa: E402
from tools.chunk.qa import review_units as ru  # noqa: E402
from tools.corpus.log import get_logger, setup_logging  # noqa: E402

log = get_logger(__name__)

NOTE_PREFIX = {"review_final": "final_review", "review_body": "body_review",
               "review_unknown": "unknown_review"}
Row = dict[str, Any]


def _match(rows: list[Row], start: int, end: int) -> Row | None:
    for row in rows:
        if int(row["line_start"]) == start and int(row["line_end"]) == end:
            return row
    return None


def _classify(row: Row, ledgers: dict[str, list[Row]]) -> tuple[str, Row] | None:
    """返回 `(reason, 依据行)`；`None` 表示"从未审过"，应保持 unknown。"""
    start, end = int(row["line_start"]), int(row["line_end"])
    final = _match(ledgers.get("review_final") or [], start, end)
    if final is not None:
        if final["confidence_tier"] == "unsure":
            return "final_unsure", final
        if final["final_content_type"] is None:
            return "final_keep_on_unknown", final
        return "final_unsure", final
    for stage in ("review_unknown", "review_body"):
        first = _match(ledgers.get(stage) or [], start, end)
        if first is not None:
            return "final_uncovered", first
    return None


def migrate_rows(rows: list[Row], ledgers: dict[str, list[Row]]) -> tuple[list[Row], dict[str, Any]]:
    """纯函数：A11 行 + 四台账 → 新 A11 行 + 统计（不写盘）。"""
    out: list[Row] = []
    stats = {"converted": 0, "kept_unknown": 0,
             "final_unsure": 0, "final_uncovered": 0, "final_keep_on_unknown": 0}
    for row in rows:
        if row.get("content_type") in (ru.NEED_HUMAN,):
            stats["kept_unknown"] += 0          # 已是终态，幂等跳过
            out.append(row)
            continue
        if row.get("content_type") != ru.UNKNOWN_TYPE:
            out.append(row)
            continue
        verdict = _classify(row, ledgers)
        if verdict is None:
            stats["kept_unknown"] += 1          # 尚未审过：保持待审态
            out.append(row)
            continue
        reason, source = verdict
        stage = str(source["stage"])
        note_id = str(source["review_id"])
        out.append({
            **row,
            "content_type": ru.NEED_HUMAN,
            "rule_id": stage,
            "decided_by": "model",
            "confidence": {"certain": 1.0, "probable": 0.8, "unsure": 0.5}[
                str(source["confidence_tier"])],
            "note": (f"{NOTE_PREFIX[stage]}:keep:{note_id}"
                     if source["final_content_type"] is None
                     else f"{NOTE_PREFIX[stage]}:{note_id}"),
            "provenance": {"ledger": stage,
                           "ledger_sha256": str(source["ledger_sha256"]),
                           "review_id": note_id,
                           "from_type": ru.UNKNOWN_TYPE,
                           "to_type": ru.NEED_HUMAN,
                           "need_human_reason": reason},
        })
        stats["converted"] += 1
        stats[reason] += 1
    return out, stats


def migrate_one(doc, *, segment_dir: Path) -> dict[str, Any]:
    """单篇迁移（原子写 A11）；无改动不写盘。"""
    path = pl.a11_path(doc, segment_dir)
    rows = ap.read_rows(path)
    ledgers = pl.load_ledgers(doc, segment_dir)
    new_rows, stats = migrate_rows(rows, ledgers)
    if new_rows != rows:
        ap.write_rows(path, new_rows)
    return {"corpus_id": doc.corpus_id, "changed": new_rows != rows, **stats}


def main() -> int:
    ap_ = argparse.ArgumentParser(description="把已审过的 unknown_need_review 迁为 need_human 终态")
    group = ap_.add_mutually_exclusive_group()
    group.add_argument("--corpus")
    group.add_argument("--group")
    group.add_argument("--all", action="store_true")
    ap_.add_argument("--dry-run", action="store_true", help="只统计（默认）")
    ap_.add_argument("--apply", action="store_true", help="写 A11")
    a = ap_.parse_args()

    segment_dir = cc.dir("segment")
    chunk_root = Path(segment_dir).parent
    try:
        scope = chunk_scope.resolve(corpus=a.corpus, group=a.group, all_docs=a.all,
                                    chunk_rows=store.read(store.default_path(chunk_root)),
                                    skip_ready=False)
    except chunk_scope.ScopeError as exc:
        ap_.error(str(exc))
    print(chunk_scope.format_plan(scope))

    total = {"converted": 0, "kept_unknown": 0,
             "final_unsure": 0, "final_uncovered": 0, "final_keep_on_unknown": 0}
    for doc in scope.to_process:
        rows = ap.read_rows(pl.a11_path(doc, segment_dir))
        ledgers = pl.load_ledgers(doc, segment_dir)
        new_rows, stats = migrate_rows(rows, ledgers)
        changed = new_rows != rows
        if changed and a.apply:
            ap.write_rows(pl.a11_path(doc, segment_dir), new_rows)
        for key in total:
            total[key] += int(stats[key])
        if changed:
            log.info(f"[migrate] {doc.corpus_id}: 转 {stats['converted']} 块 / "
                     f"保留待审 {stats['kept_unknown']} 块"
                     f"{'' if a.apply else '（dry-run）'}")
    log.info(f"[migrate] 合计 转 {total['converted']} 块（final_unsure {total['final_unsure']} / "
             f"final_uncovered {total['final_uncovered']} / "
             f"final_keep_on_unknown {total['final_keep_on_unknown']}）、"
             f"保留待审 {total['kept_unknown']} 块{'（dry-run）' if not a.apply else ''}")
    return 0


if __name__ == "__main__":
    setup_logging()
    sys.exit(main())
