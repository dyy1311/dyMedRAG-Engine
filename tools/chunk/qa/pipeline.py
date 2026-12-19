#!/usr/bin/env python3
"""pipeline.py — 五步编排。顺序只在 `run_corpus_steps` 里看：

    ① parse → ② review → ③ final → ④ 放回 → ⑤ 出门
    记账写台账，放回只改 A11，哈希只走 hashchain。

每一步只对「单篇」负责：读该篇 A11（或 ingest）、写该篇 A11/台账，失败即抛错，
由上层 `run_scope` 捕获并记 `blocked_reason`，不影响同批其它 corpus。
"""
from __future__ import annotations

from collections import Counter
from datetime import datetime
from pathlib import Path
from typing import Any, Callable, Iterable

from tools.chunk.manifest import store
from tools.chunk.qa import apply as ap
from tools.chunk.qa import hashchain as hc
from tools.chunk.qa import ledger as lg
from tools.chunk.qa import llm
from tools.chunk.qa import review_units as ru
from tools.chunk.segment.detect_blocks import build_sidecar, load_exclude_body_lines
from tools.chunk.segment.rules import BlockCoverageError, segment_lines
from tools.chunk.segment.source import SourceDoc, read_source

Row = dict[str, Any]
STEPS = ("parse", "review", "final", "apply", "guard")


def a11_path(doc: SourceDoc, segment_dir: Path) -> Path:
    return Path(segment_dir) / doc.group / f"{Path(doc.rel_path).stem}.blocks.jsonl"


def ledger_paths(doc: SourceDoc, segment_dir: Path) -> dict[str, Path]:
    base = Path(segment_dir) / doc.group
    stem = Path(doc.rel_path).stem
    return {stage: base / lg.ledger_filename(stem, stage) for stage in lg.STAGES}


def load_rows(doc: SourceDoc, segment_dir: Path) -> list[Row]:
    return ap.read_rows(a11_path(doc, segment_dir))


def _merge_ledger(*groups: Iterable[Row]) -> list[Row]:
    merged: list[Row] = []
    for group in groups:
        merged.extend(group)
    return merged


# ---------------------------------------------------------------------------
# ① parse
# ---------------------------------------------------------------------------
def parse_one(doc: SourceDoc, *, cfg: dict[str, Any], segment_dir: Path,
              pro_doc_dir: Path | None = None) -> list[Row]:
    """从 ingest 重建 A11 v0（规则 + 人工排除），原子写盘。"""
    lines = read_source(doc)
    exclude_dir = pro_doc_dir or (Path(segment_dir) / str(cfg.get("exclude_body_dir", "pro_doc")))
    exclude = load_exclude_body_lines(exclude_dir, doc.corpus_id, doc.rel_path)
    rows = build_sidecar(doc, lines, cfg, exclude_body_lines=exclude)
    path = a11_path(doc, segment_dir)
    ap.write_rows(path, rows)
    hc.open_baseline(path, corpus_id=doc.corpus_id, source_path=doc.rel_path,
                     input_sha256=doc.sha256, chunk_root=Path(segment_dir).parent)
    return rows


# ---------------------------------------------------------------------------
# ② review
# ---------------------------------------------------------------------------
REVIEW_KINDS = ("shorttext", "longtext", "expansion")


def _merge_by_id(old: list[Row], new: list[Row]) -> list[Row]:
    """台账合并：新行优先，且丢弃与新行区间重叠的旧行。

    - 同 `review_id`：直接覆盖（分路重跑不覆盖其它 `sample_kind`）；
    - 区间重叠但 id 不同（如旧的补漏行被新 segment 覆盖）：丢弃旧行，
      否则同阶段台账重叠会让 `validate_ledger` / 放回校验失败。
    """
    spans = [(int(row["line_start"]), int(row["line_end"])) for row in new]
    kept = [row for row in old
            if not any(int(row["line_start"]) <= b_end and int(row["line_end"]) >= b_start
                       for b_start, b_end in spans)]
    index = {str(row["review_id"]): row for row in kept}
    for row in new:
        index[str(row["review_id"])] = row
    return sorted(index.values(),
                  key=lambda r: (str(r["corpus_id"]), int(r["line_start"]),
                                 str(r["review_id"])))


def _no_expansion() -> dict[str, Any]:
    return {"triggered_types": [], "rounds": [], "closed": True,
            "review_status": "reviewed"}


def review_unknown_one(doc: SourceDoc, *, cfg: dict[str, Any], segment_dir: Path,
                       baseline_sha256: str, complete: Callable[..., str] | None = None,
                       reuse: bool = False, workers: int = 1) -> dict[str, Any]:
    """②-1 unknown 区间分类：只读写 `review_unknown` 台账。"""
    rows = load_rows(doc, segment_dir)
    lines = read_source(doc)
    sha = baseline_sha256
    common = dict(corpus_id=doc.corpus_id, group=doc.group, source_path=doc.rel_path,
                  input_sha256=doc.sha256)
    path = ledger_paths(doc, segment_dir)["review_unknown"]
    kept: list[Row] = [row for row in lg.read_ledger(path)
                       if reuse and row.get("blocks_sha256") == sha]
    covered = {(int(row["line_start"]), int(row["line_end"])) for row in kept}
    packets = [packet for packet in ru.build_unknown_packets(
        lines=lines, rows=rows, cfg=cfg, baseline_sha256=sha, **common)
        if not all((int(unit["line_start"]), int(unit["line_end"])) in covered
                   for unit in packet["units"])]
    new_rows, stats = llm.run_stage("review_unknown", packets, complete=complete,
                                    workers=workers)
    merged = _merge_by_id(kept, new_rows)
    lg.write_ledger(path, merged)
    return {"blocks_sha256": sha, "unknown": len(merged), "new": len(new_rows),
            "rows": len(merged), "stats": stats}


def review_one(doc: SourceDoc, *, cfg: dict[str, Any], segment_dir: Path,
               baseline_sha256: str, complete: Callable[..., str] | None = None,
               kinds: tuple[str, ...] = REVIEW_KINDS,
               workers: int = 1) -> dict[str, Any]:
    """②-2/3/4 正文重判：按 `kinds` 分路，合并写入 `review_body` 台账。"""
    rows = load_rows(doc, segment_dir)
    lines = read_source(doc)
    sha = baseline_sha256
    common = dict(corpus_id=doc.corpus_id, group=doc.group, source_path=doc.rel_path,
                  input_sha256=doc.sha256)
    path = ledger_paths(doc, segment_dir)["review_body"]
    # 只保留同一基线（当前 A11 指纹）的旧行：跨基线的旧结论既不能复用，
    # 也不能留在台账里（否则 apply 会因混合 blocks_sha256 判为 fingerprint_mismatch）。
    merged = [row for row in lg.read_ledger(path)
              if row.get("blocks_sha256") == sha]
    produced: list[Row] = []
    stats: dict[str, Any] = {}
    units = ru.review_units(lines, rows)

    for kind, selector in (("shorttext", lambda: ru.select_shorttext(units, cfg=cfg)),
                           ("longtext", lambda: ru.select_longtext(units, lines=lines,
                                                                   cfg=cfg))):
        if kind not in kinds:
            continue
        packets = ru.plan_review_packets(lines=lines, rows=rows, units=selector(),
                                         sample_kind=kind, cfg=cfg,
                                         baseline_sha256=sha, **common)
        kind_rows, kind_stats = llm.run_stage("review_body", packets, complete=complete,
                                              workers=workers)
        stats[kind] = kind_stats
        produced.extend(kind_rows)
        merged = _merge_by_id(merged, kind_rows)

    expansion_report = _no_expansion()
    if "expansion" in kinds:
        triggers = ru.expansion_triggers(merged, cfg=cfg)
        reviewed = {(int(row["line_start"]), int(row["line_end"])) for row in merged}
        positive = next((row for row in merged
                         if row.get("final_content_type") in triggers), None)
        if triggers:
            expansion_rows, expansion_report = ru.run_expansion(
                lines=lines, rows=rows, cfg=cfg, baseline_sha256=sha, **common,
                trigger_types=triggers, reviewed=reviewed, positive_sample=positive,
                review=lambda packets: llm.run_stage("review_body", packets,
                                                     complete=complete,
                                                     workers=workers)[0])
            produced.extend(expansion_rows)
            merged = _merge_by_id(merged, expansion_rows)

    lg.write_ledger(path, merged)
    return {"blocks_sha256": sha, "body": len(produced), "ledger_rows": len(merged),
            "stats": stats, "expansion": expansion_report}


# ---------------------------------------------------------------------------
# ③ final
# ---------------------------------------------------------------------------
def final_one(doc: SourceDoc, *, cfg: dict[str, Any], segment_dir: Path,
              baseline_sha256: str, complete: Callable[..., str] | None = None,
              workers: int = 1) -> dict[str, Any]:
    """③ 只对 `confidence_tier=unsure` 的条目做二次判定。"""
    rows = load_rows(doc, segment_dir)
    lines = read_source(doc)
    paths = ledger_paths(doc, segment_dir)
    first = {"review_unknown": lg.read_ledger(paths["review_unknown"]),
             "review_body": lg.read_ledger(paths["review_body"])}
    unsure = ru.select_unsure(first)
    packets = ru.plan_final_packets(lines=lines, rows=rows, units=unsure, cfg=cfg,
                                    corpus_id=doc.corpus_id, group=doc.group,
                                    source_path=doc.rel_path, input_sha256=doc.sha256,
                                    baseline_sha256=baseline_sha256)
    final_rows, stats = llm.run_stage("review_final", packets, complete=complete,
                                      workers=workers)
    lg.write_ledger(paths["review_final"], final_rows)
    return {"units": len(unsure), "rows": len(final_rows), "stats": stats}


# ---------------------------------------------------------------------------
# ⑤ 出门抽检
# ---------------------------------------------------------------------------
def book_guard(docs: Iterable[SourceDoc], *, segment_dir: Path,
               complete: Callable[..., str] | None = None) -> dict[str, Any]:
    """⑤ 出门记账：放回后按 body / 非 body 分层抽样，判断原文与 content_type 是否匹配。只写 review_guard，不放回。"""
    import sys

    from tools.chunk.qa import exit_gate as eg

    cfg = eg.load_cfg()
    docs = list(docs)
    works: list[Row] = []
    finals: dict[str, str] = {}
    for doc in docs:
        path = a11_path(doc, segment_dir)
        rows = load_rows(doc, segment_dir)
        finals[doc.corpus_id] = hc.final_pointer(path)
        works.append({
            "corpus_id": doc.corpus_id, "layer": doc.layer, "group": doc.group,
            "source_path": doc.rel_path, "input_sha256": doc.sha256,
            "source": read_source(doc), "rows": rows,
        })
    samples = eg.plan_samples(
        works, seed=cfg["seed"], l1_l4_per_group=cfg["l1_l4_per_group"],
        l5_l6_per_group=cfg["l5_l6_per_group"])
    chat = complete or (lambda messages: llm.chat(messages, slot="llm"))
    by_corpus: dict[str, list[Row]] = {doc.corpus_id: [] for doc in docs}
    for sample in samples:
        matched = eg._judge(sample, chat)
        cid = str(sample["corpus_id"])
        by_corpus.setdefault(cid, []).append({
            "review_id": lg.make_review_id(cid, int(sample["line_start"]),
                                           int(sample["line_end"]), "review_guard"),
            "corpus_id": cid, "stage": "review_guard", "sample_kind": None,
            "line_start": int(sample["line_start"]),
            "line_end": int(sample["line_end"]),
            "initial_content_type": sample["content_type"],
            "final_content_type": None,
            "confidence_tier": "certain",
            "reason": f"{eg._MATCH}{'true' if matched else 'false'}",
            "evidence_lines": [int(sample["line_start"])],
            "input_sha256": next(work["input_sha256"] for work in works
                                 if work["corpus_id"] == cid),
            "blocks_sha256": finals[cid],
            "upstream_ledger_sha256": None,
        })
    checked = [{**work, "ledgers": {"review_guard": by_corpus.get(str(work["corpus_id"]), [])}}
               for work in works]
    issues = eg.guard_exit_issues(checked)
    if issues:
        raise ap.ApplyError("；".join(issues))
    for work in works:
        layer = str(work["layer"])
        eligible = eg._eligible(list(work["rows"]))
        if layer in {"L1", "L4"} and not eligible:
            print("warning: 合格块数为 0，guard 0 行，出门通过", file=sys.stderr)
    for layer in ("L5", "L6"):
        group = [work for work in works if str(work["layer"]) == layer]
        if group and not any(eg._eligible(list(work["rows"])) for work in group):
            print("warning: 合格块数为 0，guard 0 行，出门通过", file=sys.stderr)
    for doc in docs:
        lg.write_ledger(ledger_paths(doc, segment_dir)["review_guard"],
                        by_corpus.get(doc.corpus_id, []))
    by_stat = {}
    for cid, rows in by_corpus.items():
        by_stat[cid] = {
            "rows": len(rows),
            "mismatched": sum(1 for row in rows if str(row.get("reason")).endswith("false")),
        }
    return {"rows": sum(item["rows"] for item in by_stat.values()), "by_corpus": by_stat}


# ---------------------------------------------------------------------------
# ⑤ apply
# ---------------------------------------------------------------------------
def load_ledgers(doc: SourceDoc, segment_dir: Path) -> dict[str, list[Row]]:
    return {stage: lg.read_ledger(path)
            for stage, path in ledger_paths(doc, segment_dir).items()}


def apply_one(doc: SourceDoc, *, cfg: dict[str, Any], segment_dir: Path,
              baseline_sha256: str, line_count: int | None = None) -> dict[str, Any]:
    """④ 放回：按 unknown → body → final 改 A11。不算哈希。"""
    del cfg
    path = a11_path(doc, segment_dir)
    ledgers = load_ledgers(doc, segment_dir)
    return ap.apply_corpus_file(
        path, ledgers, baseline_sha256=baseline_sha256, corpus_id=doc.corpus_id,
        line_count=line_count or doc.line_count)


# ---------------------------------------------------------------------------
# manifest 记账
# ---------------------------------------------------------------------------
def build_manifest_row(doc: SourceDoc, *, segment_dir: Path, chunk_root: Path,
                       status: str, blocked_reason: str | None = None,
                       hashes: Row | None = None,
                       previous: Row | None = None,
                       now: str | None = None) -> Row:
    """A13 行。哈希由 hashchain 先算好再传入；状态不决定哈希是否留空。"""
    path = a11_path(doc, segment_dir)
    rows = ap.read_rows(path) if path.exists() else []
    if hashes is None:
        blocks_sha256 = (previous or {}).get("blocks_sha256")
        a11_sha256 = (previous or {}).get("a11_sha256")
        # 调用方没传入哈希：上一行已有台账引用就沿用（update_chunk_manifest 的契约）；
        # 上一行没有时按盘上文件字节登记，保证新建行能看见已写出的台账。
        if previous and previous.get("ledgers"):
            ledgers = previous["ledgers"]
        else:
            ledgers = store.ledger_refs(
                doc.corpus_id, ledger_paths(doc, segment_dir).values(),
                chunk_root=chunk_root)
    else:
        blocks_sha256 = hashes.get("blocks_sha256")
        a11_sha256 = hashes.get("a11_sha256")
        ledgers = hashes.get("ledgers") or []
    row = {
        "corpus_id": doc.corpus_id, "layer": doc.layer,
        "source_type": doc.source_type, "input_path": doc.rel_path,
        "input_sha256": doc.sha256, "line_count": doc.line_count,
        "content_types": dict(sorted(Counter(r["content_type"] for r in rows).items())),
        "blocks_path": store.relative(path, chunk_root) if path.exists() else "",
        "blocks_sha256": blocks_sha256,
        "chunk_status": status,
        "updated_at": now or datetime.now().isoformat(timespec="seconds"),
        "a11_sha256": a11_sha256,
        "ledgers": ledgers,
        "blocked_reason": blocked_reason,
    }
    if previous and status != "failed":
        same = {k: v for k, v in previous.items() if k != "updated_at"} == \
               {k: v for k, v in row.items() if k != "updated_at"}
        if same:
            row["updated_at"] = previous["updated_at"]
    return row


def write_qa_status(chunk_root: Path, verdicts: dict[str, bool]) -> None:
    """按篇写 chunk_status 与 blocked_reason。通过 ready，不通过 failed + qa_failed。不新建行。"""
    path = store.default_path(chunk_root)
    existing = store.read(path)
    by_id = {str(row.get("corpus_id")): row for row in existing}
    now = datetime.now().isoformat(timespec="seconds")
    updates = []
    for cid, ok in verdicts.items():
        row = by_id.get(str(cid))
        if row is None:
            raise RuntimeError(f"{cid} 总账没有这一篇，QA 不新建行")
        updates.append({**row, "chunk_status": "ready" if ok else "failed",
                        "blocked_reason": None if ok else "qa_failed", "updated_at": now})
    if updates:
        store.write(path, store.merge(existing, updates), expected_rows=len(existing))


def run_corpus_steps(doc: SourceDoc, *, cfg: dict[str, Any], segment_dir: Path,
                     chunk_root: Path, steps: Iterable[str] = STEPS,
                     complete: Callable[..., str] | None = None,
                     segments_cfg: dict[str, Any] | None = None,
                     workers: int = 1) -> dict[str, Any]:
    """① 解析 ② 记账 ③ 终审 ④ 放回 ⑤ 出门。哈希只在这里调用 hashchain。"""
    order = [step for step in STEPS if step in set(steps)]
    detail: dict[str, Any] = {}
    path = a11_path(doc, segment_dir)
    paths = ledger_paths(doc, segment_dir)
    try:
        if "parse" in order:
            parse_one(doc, cfg=segments_cfg or {}, segment_dir=segment_dir)
        baseline = hc.baseline_pointer(path)
        detail["baseline_sha256"] = baseline
        if "review" in order:
            detail["unknown"] = review_unknown_one(
                doc, cfg=cfg, segment_dir=segment_dir, baseline_sha256=baseline,
                complete=complete, workers=workers)
            detail["review"] = review_one(
                doc, cfg=cfg, segment_dir=segment_dir, baseline_sha256=baseline,
                complete=complete, workers=workers)
            hc.seal_first_pass(paths, baseline)
        if "final" in order:
            detail["final"] = final_one(
                doc, cfg=cfg, segment_dir=segment_dir, baseline_sha256=baseline,
                complete=complete, workers=workers)
            hc.seal_final_ledger(paths, baseline)
        if "apply" in order:
            for stage in lg.STAGES:
                hc.ensure_file(paths[stage])
            detail["apply"] = apply_one(
                doc, cfg=cfg, segment_dir=segment_dir, baseline_sha256=baseline,
                line_count=doc.line_count)
            if not str(hc.latest_version(path).get("final_sha256") or ""):
                detail["final_sha256"] = hc.seal_a11(path, chunk_root=chunk_root)
            else:
                detail["final_sha256"] = hc.final_pointer(path)
        if "guard" in order:
            detail["guard"] = book_guard([doc], segment_dir=segment_dir, complete=complete)
            hc.seal_guard(paths["review_guard"], hc.final_pointer(path))
        # 封口只确定 A11。提前写 ready 会让分步执行的出门抽查和 QA 跳过这篇。
        return {"status": "pending", "blocked_reason": None, "detail": detail}
    except BlockCoverageError:
        return {"status": "failed", "blocked_reason": "coverage_error", "detail": detail}
    except ap.ApplyError as exc:
        reason = "fingerprint_mismatch" if "fingerprint" in str(exc) else "ledger_invalid"
        return {"status": "failed", "blocked_reason": reason,
                "detail": {**detail, "error": str(exc)}}
    except hc.HashChainError as exc:
        return {"status": "failed", "blocked_reason": "ledger_invalid",
                "detail": {**detail, "error": str(exc)}}
    except (lg.LedgerError, ru.UnitError, llm.LLMError) as exc:
        return {"status": "failed", "blocked_reason": "ledger_invalid",
                "detail": {**detail, "error": str(exc)}}
    except OSError as exc:
        return {"status": "failed", "blocked_reason": "input_error",
                "detail": {**detail, "error": str(exc)}}


# ---------------------------------------------------------------------------
# 批量编排（范围 × 步骤 × 记账）
# ---------------------------------------------------------------------------
def _archive_before(doc: SourceDoc, *, segment_dir: Path, chunk_root: Path,
                    run: str, keep: int) -> None:
    """`--from parse` 前归档旧 A11 与旧台账（失败即抛错，不写 A11）。"""
    from tools.chunk.qa import lifecycle as lc

    files = [a11_path(doc, segment_dir), *ledger_paths(doc, segment_dir).values()]
    if any(path.exists() for path in files):
        lc.archive_corpus(chunk_root, run, doc.corpus_id, files)
        lc.prune_archives(chunk_root, keep)


def run_scope(scope, *, cfg: dict[str, Any], segment_dir: Path, chunk_root: Path,
              steps: Iterable[str] = STEPS, complete: Callable[..., str] | None = None,
              segments_cfg: dict[str, Any] | None = None, run: str | None = None,
              from_step: str = "apply", workers: int = 1,
              corpus_ids_by_path: dict[str, str] | None = None) -> dict[str, Any]:
    """按范围跑步骤、写 A11/台账、增量记账（不重算其它 corpus）。"""
    manifest_file = store.default_path(chunk_root)
    existing = store.read(manifest_file)
    by_id = {str(row["corpus_id"]): row for row in existing}
    updates: list[Row] = []
    results: dict[str, Any] = {}
    run_id = run or datetime.now().strftime("%Y%m%d-%H%M%S")
    keep = int(cfg.get("archive_keep", 3)) if "archive_keep" in cfg else 3

    if any(step == "parse" for step in steps):
        # FR-23：① A11 一旦重建，旧台账指纹必然失配 → 重建前一律先归档
        for doc in scope.to_process:
            _archive_before(doc, segment_dir=segment_dir, chunk_root=chunk_root,
                            run=run_id, keep=keep)

    for doc in scope.to_process:
        outcome = run_corpus_steps(doc, cfg=cfg, segment_dir=segment_dir,
                                   chunk_root=chunk_root, steps=steps,
                                   complete=complete, segments_cfg=segments_cfg,
                                   workers=workers)
        results[doc.corpus_id] = outcome
        a11 = a11_path(doc, segment_dir)
        paths = ledger_paths(doc, segment_dir)
        hashes = None
        if a11.exists():
            try:
                version = hc.latest_version(a11)
            except hc.HashChainError:
                version = None
            if version is not None:
                previous = by_id.get(doc.corpus_id) or {}
                if all(item.exists() for item in paths.values()):
                    ledgers = hc.file_refs(doc.corpus_id, paths, chunk_root=chunk_root)
                else:
                    ledgers = previous.get("ledgers") or []
                hashes = {
                    "blocks_sha256": version.get("baseline_sha256"),
                    "a11_sha256": str(version.get("final_sha256") or "") or None,
                    "ledgers": ledgers,
                }
        row = build_manifest_row(
            doc, segment_dir=segment_dir, chunk_root=chunk_root,
            status=outcome["status"], blocked_reason=outcome["blocked_reason"],
            hashes=hashes, previous=by_id.get(doc.corpus_id))
        ran = set(steps)
        if (outcome["status"] == "pending" and "apply" in ran and "guard" in ran
                and hashes and hashes.get("a11_sha256")):
            try:
                hc.inspect(a11=a11, paths=paths, manifest_row=row)
            except hc.HashChainError as exc:
                row["chunk_status"] = "failed"
                row["blocked_reason"] = "ledger_invalid"
                outcome["status"] = "failed"
                outcome["blocked_reason"] = "ledger_invalid"
                outcome.setdefault("detail", {})["error"] = str(exc)
        updates.append(row)

    # 被拒绝的输入：只改状态。已写下的哈希不动。
    for key, reason in scope.rejected:
        del reason
        cid = (corpus_ids_by_path or {}).get(key, key)
        if cid in by_id and str(by_id[cid].get("corpus_id")) == cid:
            updates.append({**by_id[cid], "chunk_status": "failed",
                            "blocked_reason": "input_error"})

    merged = store.merge(existing, updates)
    store.write(manifest_file, merged, expected_rows=len(existing))
    return {"run_id": run_id, "scope": scope.to_dict(), "results": results,
            "manifest": merged}


def batch_summary(rows: list[Row], *, run_id: str | None = None,
                  changed: Iterable[str] = ()) -> dict[str, Any]:
    """报告 `batch` 段：从 manifest 汇总全库状态（不重算指标）。"""
    ready = [r for r in rows if r.get("chunk_status") == "ready"]
    failed = [r for r in rows if r.get("chunk_status") == "failed"]
    touched = set(changed)
    stale = sorted(str(r["corpus_id"]) for r in ready
                   if r.get("a11_sha256") and str(r["corpus_id"]) in touched)
    return {"corpora": len(rows), "ready": len(ready), "failed": len(failed),
            "last_run_id": run_id, "stale_for": stale}


def backfill_upstream(scope, *, segment_dir: Path, chunk_root: Path) -> dict[str, Any]:
    """旧补链入口。哈希重置走 hashchain，这里不再写账。"""
    del scope, segment_dir, chunk_root
    raise hc.HashChainError(
        "补链已并入哈希刷新：python -m tools.chunk.qa.hashchain "
        "--corpus <id> --source-sha256 <该篇既往版本哈希>")
