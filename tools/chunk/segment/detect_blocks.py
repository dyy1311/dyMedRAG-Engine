#!/usr/bin/env python3
"""detect_blocks.py — 区块解析（A11 sidecar，只标记不删除）。

输入：corpus `ingest` 最终态（层 manifest 定位 + MANIFEST 指纹）
输出：`chunk/segment/<group>/{stem}.blocks.jsonl`（8 字段长表）+ `needs_review_{date}.jsonl`
约束：区间无缝覆盖 [1, total_lines]；ingest 零改写；--dry-run 默认，--apply 落盘，--verify 只读比对。
退出码：0 通过 / 1 发现项（指纹/区间/枚举/复核不一致） / 2 用法错误。
"""
from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT))

from tools.chunk import config as cc  # noqa: E402
from tools.chunk.qa.ledger import STAGES  # noqa: E402
from tools.chunk.segment.rules import BlockCoverageError, segment_lines  # noqa: E402
from tools.chunk.segment.source import SourceDoc, SourceError, iter_sources, read_source  # noqa: E402
from tools.corpus.field_contract import validate_row  # noqa: E402
from tools.corpus.log import get_logger, setup_logging  # noqa: E402

log = get_logger(__name__)

FIELDS = ("corpus_id", "content_type", "line_start", "line_end",
          "rule_id", "decided_by", "confidence", "note")
PROVENANCE_KEYS = ("ledger", "ledger_sha256", "review_id", "from_type", "to_type")


class SidecarError(ValueError):
    """sidecar 行不满足 A11 契约。"""


_NEED_HUMAN_REASON = {"final_unsure", "final_uncovered", "final_keep_on_unknown"}


def _validate_provenance(index: int, provenance: object) -> None:
    """provenance 结构校验。普通变更 5 个键；终态 need_human 再多 need_human_reason。"""
    if not isinstance(provenance, dict):
        raise SidecarError(f"第 {index} 行 provenance 必须为对象")
    keys = set(provenance)
    base = set(PROVENANCE_KEYS)
    if keys == base | {"need_human_reason"}:
        if provenance.get("to_type") != "need_human":
            raise SidecarError(f"第 {index} 行 need_human_reason 只允许终态")
        if provenance.get("need_human_reason") not in _NEED_HUMAN_REASON:
            raise SidecarError(
                f"第 {index} 行 need_human_reason 非法: {provenance.get('need_human_reason')!r}")
    elif keys != base:
        raise SidecarError(f"第 {index} 行 provenance 键不符: {sorted(provenance)}")
    elif provenance.get("to_type") == "need_human":
        raise SidecarError(f"第 {index} 行终态缺 need_human_reason")
    if provenance["ledger"] not in STAGES:
        raise SidecarError(f"第 {index} 行 provenance.ledger 非法: {provenance['ledger']!r}")
    if provenance["from_type"] == provenance["to_type"]:
        raise SidecarError(f"第 {index} 行 provenance 变更前后类型相同")
    for key in ("ledger_sha256",):
        value = str(provenance[key])
        if len(value) != 64 or any(c not in "0123456789abcdef" for c in value):
            raise SidecarError(f"第 {index} 行 provenance.{key} 不是 sha256")


def validate_rows(rows: list[dict]) -> None:
    """B-14/B-15：字段齐全 + 枚举合法（契约唯一事实源）。

    F57：`line_ranges` 仅允许出现在 blank 集合行（元素为 1-based `[start,end]`、升序不重叠）。
    0012：`provenance` 仅允许出现在发生类型变更的行，键集合固定。
    """
    for i, row in enumerate(rows, start=1):
        missing = [f for f in FIELDS if f not in row]
        if missing:
            raise SidecarError(f"第 {i} 行缺字段: {', '.join(missing)}")
        issues = validate_row("blocks", row)
        if issues:
            raise SidecarError(f"第 {i} 行契约不符: {'; '.join(issues)}")
        provenance = row.get("provenance")
        if provenance is not None:
            _validate_provenance(i, provenance)
        ranges = row.get("line_ranges")
        if ranges is None:
            continue
        if row["content_type"] != "blank":
            raise SidecarError(
                f"第 {i} 行 line_ranges 仅允许出现在 blank 行（{row['content_type']}）")
        if not ranges:
            raise SidecarError(f"第 {i} 行 line_ranges 为空")
        for item in ranges:
            if not (isinstance(item, (list, tuple)) and len(item) == 2
                    and all(isinstance(x, int) and not isinstance(x, bool) for x in item)
                    and 1 <= item[0] <= item[1]):
                raise SidecarError(f"第 {i} 行 line_ranges 元素非法: {item!r}")
        if any(int(a[1]) >= int(b[0]) for a, b in zip(ranges, ranges[1:])):
            raise SidecarError(f"第 {i} 行 line_ranges 未升序或区间重叠")


def load_exclude_body_lines(pro_doc_dir: Path, corpus_id: str, source_path: str) -> list[tuple[int, int]]:
    """F36：从 pro_doc_dir 加载人工排除表，按 corpus_id/source_path 匹配；无匹配/空则返回 []。"""
    if not pro_doc_dir.exists():
        return []
    for p in sorted(pro_doc_dir.glob("*.json")):
        try:
            data = json.loads(p.read_text(encoding="utf-8"))
        except (json.JSONDecodeError, OSError):
            continue
        if data.get("corpus_id") == corpus_id or data.get("source_path") == source_path:
            ranges = data.get("exclude_body_lines") or []
            return [tuple(r) for r in ranges
                    if isinstance(r, (list, tuple)) and len(r) == 2]
    return []


def build_sidecar(doc: SourceDoc, lines: list[str], cfg: dict,
                  exclude_body_lines: list[tuple[int, int]] | None = None) -> list[dict]:
    """纯函数：源文本行 → A11 行（已校验）；可选 exclude_body_lines 人工排除非核心正文。"""
    stem = Path(doc.rel_path).stem
    blocks = segment_lines(lines, stem=stem, cfg=cfg, exclude_body_lines=exclude_body_lines)
    rows = []
    for b in blocks:
        row = {"corpus_id": doc.corpus_id}
        row.update({k: getattr(b, k) for k in FIELDS[1:]})
        if b.line_ranges:
            row["line_ranges"] = [list(r) for r in b.line_ranges]
        rows.append(row)
    validate_rows(rows)
    return rows


def write_sidecar(path: Path, rows: list[dict]) -> None:
    """原子写；同一输入逐字节一致（B-11）。"""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    with tmp.open("w", encoding="utf-8", newline="\n") as f:
        for row in rows:
            f.write(json.dumps(row, ensure_ascii=False) + "\n")
    os.replace(tmp, path)


def _read_sidecar(path: Path) -> list[dict]:
    return [json.loads(l) for l in path.read_text(encoding="utf-8").splitlines() if l.strip()]


def verify_sidecar(path: Path, rows: list[dict]) -> list[str]:
    """只读复核：文件内容与重算结果逐行一致。"""
    if not path.exists():
        return [f"缺失 sidecar: {path}"]
    try:
        disk = _read_sidecar(path)
    except json.JSONDecodeError as e:
        return [f"sidecar 非法 JSON: {path} ({e})"]
    if disk != rows:
        for i, (a, b) in enumerate(zip(disk, rows), start=1):
            if a != b:
                return [f"第 {i} 块不一致：磁盘 {a} / 期望 {b}"]
        return [f"行数不一致：磁盘 {len(disk)} / 期望 {len(rows)}"]
    return []


def run(group: str = "all", *, apply: bool = False, ingest_root: Path | None = None,
        manifest_path: Path | None = None, segment_dir: Path | None = None,
        reports_dir: Path | None = None, cfg: dict | None = None,
        corpus: str | None = None, new_only: bool = False,
        changed_only: bool = False, all_docs: bool = False,
        chunk_rows: list[dict] | None = None, force: bool = False) -> dict:
    """① parse：按范围从 ingest 重建 A11 v0（只产规则结果，不产候选清单）。"""
    from tools.chunk import scope as chunk_scope
    from tools.chunk.qa import pipeline as pl

    cfg = cfg or cc.segment_section()
    seg_dir = segment_dir or cc.dir("segment")
    chunk_root = Path(seg_dir).parent
    scope = chunk_scope.resolve(
        corpus=corpus, group=None if group in (None, "all") else group,
        new_only=new_only, changed_only=changed_only, all_docs=all_docs,
        ingest_root=ingest_root, manifest_path=manifest_path,
        chunk_rows=chunk_rows or [], force=force)
    from tools.chunk.qa import lifecycle as lc

    run = lc.run_id()
    keep = int(cfg.get("archive_keep", 3))
    files, rows_n = [], 0
    for doc in scope.to_process:
        if not apply:
            lines = read_source(doc)
            exclude_dir = Path(seg_dir) / str(cfg.get("exclude_body_dir", "pro_doc"))
            rows = build_sidecar(
                doc, lines, cfg,
                exclude_body_lines=load_exclude_body_lines(
                    exclude_dir, doc.corpus_id, doc.rel_path))
            rows_n += len(rows)
            log.info(f"[segment] {doc.corpus_id}: {doc.line_count} 行 → {len(rows)} 块（dry-run）")
            continue
        old_files = [pl.a11_path(doc, seg_dir),
                     *pl.ledger_paths(doc, seg_dir).values()]
        if any(p.exists() for p in old_files):
            lc.archive_corpus(chunk_root, run, doc.corpus_id, old_files)
            lc.prune_archives(chunk_root, keep)
        rows = pl.parse_one(doc, cfg=cfg, segment_dir=seg_dir)
        files.append(str(pl.a11_path(doc, seg_dir)))
        rows_n += len(rows)
        log.info(f"[segment] {doc.corpus_id}: {doc.line_count} 行 → {len(rows)} 块")
    return {"files": files, "rows": rows_n, "scope": scope}


def review_gate() -> tuple[float, dict[str, float]]:
    """风险门口径（与 ⑤ 同源）：`body_review` 全局上限 + 单作品例外表。

    `--verify` 必须与放回用同一口径，否则「已按例外放行」的篇会被误报阻断。
    """
    review_cfg = dict(cc.load()["body_review"])
    overrides = {str(k): float(v)
                 for k, v in (review_cfg.get("body_reclassify_max_overrides") or {}).items()}
    return float(review_cfg.get("body_reclassify_max", 0.15)), overrides


def verify_corpus(doc, *, cfg: dict, segment_dir: Path) -> list[str]:
    """只读复核：重算 A11 v0 → 内存回放四张台账 → 与磁盘逐行比对。"""
    from tools.chunk.qa import apply as ap
    from tools.chunk.qa import pipeline as pl

    lines = read_source(doc)
    pro_doc_dir = segment_dir / str(cfg.get("exclude_body_dir", "pro_doc"))
    base = build_sidecar(
        doc, lines, cfg,
        exclude_body_lines=load_exclude_body_lines(pro_doc_dir, doc.corpus_id, doc.rel_path))
    path = pl.a11_path(doc, segment_dir)
    if not path.exists():
        return [f"缺失 A11: {path}"]
    disk = _read_sidecar(path)
    ledgers = {stage: [row for row in rows if row.get("corpus_id") == doc.corpus_id]
               for stage, rows in pl.load_ledgers(doc, segment_dir).items()}
    risk_max, overrides = review_gate()
    from tools.chunk.qa import hashchain as hc
    try:
        baseline = hc.baseline_pointer(path)
        result = ap.apply_corpus(
            base, ledgers, baseline_sha256=baseline, corpus_id=doc.corpus_id,
            line_count=doc.line_count, risk_max=risk_max, overrides=overrides)
    except ValueError as exc:
        return [f"回放失败：{exc}"]
    if result["blocked_reason"]:
        return [f"风险门阻断：{result['blocked_reason']}"]
    return verify_sidecar(path, result["rows"])


def main() -> int:
    ap_ = argparse.ArgumentParser(description="A11 区块解析（只标记不删除）")
    group = ap_.add_mutually_exclusive_group()
    group.add_argument("--corpus")
    group.add_argument("--group")
    group.add_argument("--new-only", action="store_true")
    group.add_argument("--changed-only", action="store_true")
    group.add_argument("--all", action="store_true")
    modes = ap_.add_mutually_exclusive_group()
    modes.add_argument("--dry-run", action="store_true", help="只出计划（默认）")
    modes.add_argument("--apply", action="store_true", help="写出 sidecar")
    modes.add_argument("--verify", action="store_true", help="只读复核（重算 + 回放比对）")
    ap_.add_argument("--from", dest="from_step", default="parse",
                     choices=("parse",), help="① parse 是流程起点")
    ap_.add_argument("--force", action="store_true", help="忽略 --skip-ready")
    ap_.add_argument("--repeat-n", type=int, help="覆盖 chunk_config.segment.repeat_n")
    a = ap_.parse_args()
    cfg = cc.segment_section()
    if a.repeat_n:
        cfg["repeat_n"] = a.repeat_n
    from tools.chunk import scope as chunk_scope
    from tools.chunk.manifest import store

    chunk_root = Path(cc.dir("segment")).parent
    try:
        scope = chunk_scope.resolve(
            corpus=a.corpus, group=a.group, new_only=a.new_only,
            changed_only=a.changed_only, all_docs=a.all,
            chunk_rows=store.read(store.default_path(chunk_root)),
            skip_ready=not a.force and not a.verify, force=a.force)
    except chunk_scope.ScopeError as exc:
        ap_.error(str(exc))
    print(chunk_scope.format_plan(scope))
    try:
        if a.verify:
            bad = 0
            for doc in scope.to_process:
                issues = verify_corpus(doc, cfg=cfg, segment_dir=cc.dir("segment"))
                for msg in issues:
                    log.error(f"[verify] {doc.corpus_id}: {msg}")
                bad += 1 if issues else 0
            return 1 if bad else 0
        result = run(a.group or "all", apply=a.apply, cfg=cfg,
                     corpus=a.corpus, new_only=a.new_only,
                     changed_only=a.changed_only, all_docs=a.all,
                     chunk_rows=store.read(store.default_path(chunk_root)),
                     force=a.force)
        log.info(f"[{'apply' if a.apply else 'dry-run'}] "
                 f"{len(result['files'])} 文件 / {result['rows']} 块")
        return 0
    except ValueError as e:
        log.error(f"[fail] {e}")
        return 1


if __name__ == "__main__":
    setup_logging()
    sys.exit(main())
