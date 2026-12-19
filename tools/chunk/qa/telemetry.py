#!/usr/bin/env python3
"""telemetry.py — LLM 调用计数与耗时记账（`chunk/.llm_stats.jsonl`）。

定位：运行级遥测，不是制品。A11/台账/报告契约不变，qa 报告 `cost` 段从本文件读取
`llm_calls / by_stage / elapsed_s`，缺文件时保持 `not_measured` 并只报台账推导的
`failures`。

纪律：
  - 只追加（O_APPEND），不重写；并发进程追加不会互相截断；
  - 行内只记计数与耗时，不记正文、不记密钥；
  - `run_id` 由调用方传入，qa 用同一个 id 聚合。
"""
from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any, Iterable

Row = dict[str, Any]
NAME = ".llm_stats.jsonl"


def stats_path(chunk_root: Path | None = None) -> Path:
    root = Path(chunk_root) if chunk_root else _chunk_root()
    return root / NAME


def _chunk_root() -> Path:
    from tools.chunk import config as cc

    return cc.chunk_root()


def record(*, run_id: str, stage: str, corpus_id: str, stats: Row,
           kind: str | None = None, workers: int = 1,
           elapsed_s: float | None = None,
           chunk_root: Path | None = None) -> Row:
    """追加一条计数行（一 corpus × 一阶段 × 一采样路）。"""
    entry = {
        "ts": _now(),
        "run_id": run_id,
        "stage": stage,
        "kind": kind,
        "corpus_id": corpus_id,
        "packets": int(stats.get("packets", stats.get("calls", 0))),
        "units": int(stats.get("units", 0)),
        "unsure": int(stats.get("unsure", 0)),
        "failed": int(stats.get("failed", 0)),
        "elapsed_s": round(float(elapsed_s if elapsed_s is not None
                                 else stats.get("elapsed_s", 0.0)), 2),
        "workers": int(workers),
    }
    path = stats_path(chunk_root)
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as handle:
        handle.write(json.dumps(entry, ensure_ascii=False) + "\n")
        handle.flush()
        os.fsync(handle.fileno())
    return entry


def current_run_id(chunk_root: Path | None = None) -> str:
    """粘性 run_id：默认沿用 `chunk/.run_id`，不存在则生成并落盘。

    让 `review_body` 与后续 `qa_chunk` 在不显式传 `--run-id` 时也指向同一次运行。
    """
    path = (Path(chunk_root) if chunk_root else _chunk_root()) / ".run_id"
    if path.exists():
        value = path.read_text(encoding="utf-8").strip()
        if value:
            return value
    from datetime import datetime

    value = datetime.now().strftime("%Y%m%d-%H%M%S")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(value + "\n", encoding="utf-8")
    return value


def reset_run_id(value: str, chunk_root: Path | None = None) -> str:
    path = (Path(chunk_root) if chunk_root else _chunk_root()) / ".run_id"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(str(value) + "\n", encoding="utf-8")
    return str(value)


def read(*, run_id: str | None = None,
         chunk_root: Path | None = None) -> list[Row]:
    """读取计数行；给定 `run_id` 时只返回该次运行。"""
    path = stats_path(chunk_root)
    if not path.exists():
        return []
    rows: list[Row] = []
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            entry = json.loads(line)
        except json.JSONDecodeError:
            continue
        if run_id and str(entry.get("run_id")) != str(run_id):
            continue
        rows.append(entry)
    return rows


def cost_section(entries: Iterable[Row]) -> dict[str, Any] | None:
    """聚合为 qa 报告 `cost` 段；无条目返回 None（保持 not_measured）。"""
    entries = list(entries)
    if not entries:
        return None
    by_stage: dict[str, Row] = {}
    for entry in entries:
        stage = str(entry["stage"])
        key = f"{stage}:{entry['kind']}" if entry.get("kind") else stage
        bucket = by_stage.setdefault(key, {"calls": 0, "units": 0, "unsure": 0,
                                           "failed": 0, "elapsed_s": 0.0})
        bucket["calls"] += int(entry.get("packets", 0))
        bucket["units"] += int(entry.get("units", 0))
        bucket["unsure"] += int(entry.get("unsure", 0))
        bucket["failed"] += int(entry.get("failed", 0))
        bucket["elapsed_s"] = round(bucket["elapsed_s"] + float(entry.get("elapsed_s", 0.0)), 2)
    stamps = sorted(str(entry["ts"]) for entry in entries if entry.get("ts"))
    wall = 0.0
    if len(stamps) >= 2:
        wall = _seconds_between(stamps[0], stamps[-1])
    return {
        "llm_calls": sum(item["calls"] for item in by_stage.values()),
        "by_stage": by_stage,
        "elapsed_s": round(sum(item["elapsed_s"] for item in by_stage.values()), 2),
        "wall_elapsed_s": wall,
        "workers": max((int(entry.get("workers", 1)) for entry in entries), default=1),
        "corpora": len({entry.get("corpus_id") for entry in entries}),
        "source": "measured",
    }


def _now() -> str:
    from datetime import datetime

    return datetime.now().isoformat(timespec="seconds")


def _seconds_between(start: str, end: str) -> float:
    from datetime import datetime

    try:
        delta = datetime.fromisoformat(end) - datetime.fromisoformat(start)
    except ValueError:
        return 0.0
    return round(delta.total_seconds(), 2)
