#!/usr/bin/env python3
"""scope_L5_L6.py — 选篇：文献范围解析、增量判定与上游拒收处理（只产计划，不写盘）。

职责（spec 0010 §6.0 C-1/C-2、§6.6）：
  - **只读**：读 A2 台账（经 `source_L5_L6`）、A13 `chunk/manifest.jsonl`；
  - **不写盘**：计划只在内存/标准输出；A11/A13/备份都由后续 ②⑤ 步骤负责；
  - **不搬运正文**：只持有 `LitSource` 指针。

三种「不重跑」裁决（对齐 `scope.py` 的 `--new-only/--changed-only/--skip-ready`）：
  | 场景 | 依据 | 结果 |
  |---|---|---|
  | 无 A13 行 | 首次处理 | `new` → 处理 |
  | A13 行 `input_sha256` 与当前指纹相同且 `chunk_status=ready` 且 `a11_sha256` 非空 | 未变更 | `skipped: ready+unchanged` |
  | 指纹不同 / 行未 ready / `a11_sha256` 为空 | 语料变更或上次未完成 | `rerun` → 处理 |

上游拒收处理（`source_L5_L6.Issue` 三码 → 责任动作）：
  - `input_error`  → `fix_input`（补文件 / 补 A1 登记 / 换投影）
  - `fingerprint_mismatch` → `rerun_corpus`（语料被改但未重新入库，须回流 corpus 重算账本）
  - `ledger_invalid` → `fix_ledger`（台账行非法，回流 corpus 修台账）
  若被拒条目在 A13 中已是 `ready`，额外标 `stale_ready`（账本指向已不可用的输入），
  交由人工/`cleanup_L5_L6` 处置，**本工具不自动删账本**。

退出码：0=计划正常且无拒收/孤儿；1=存在拒收或孤儿（发现项）；2=范围参数冲突或 A13 不可读。
"""
from __future__ import annotations

import argparse
import json
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from tools.chunk.L5_6 import source_L5_L6 as src
from tools.chunk.manifest import store

MODES = ("corpus", "group", "new-only", "changed-only", "all")
LAYER_LIST = ("L5", "L6")

# 三码 → 责任动作（写入计划的 action 列，便于分派）
ACTION_BY_CODE: dict[str, str] = {
    src.ERR_INPUT: "fix_input",
    src.ERR_FINGERPRINT: "rerun_corpus",
    src.ERR_LEDGER: "fix_ledger",
}


class ScopeError(ValueError):
    """范围参数冲突或配置不可用（退出码 2）。"""


@dataclass(frozen=True)
class Reject:
    """上游拒收条目（带责任动作与「账本已 ready」标记）。"""

    rel_path: str
    code: str
    detail: str
    corpus_id: str = ""
    stale_ready: bool = False

    @property
    def action(self) -> str:
        return ACTION_BY_CODE.get(self.code, "investigate")

    def to_dict(self) -> dict[str, Any]:
        return {"corpus_id": self.corpus_id, "input_path": self.rel_path,
                "code": self.code, "action": self.action,
                "stale_ready": self.stale_ready, "detail": self.detail}

    def __str__(self) -> str:
        flag = " stale_ready=yes" if self.stale_ready else ""
        return (f"{self.corpus_id or self.rel_path} [{self.code}] "
                f"action={self.action}{flag} path={self.rel_path} :: {self.detail}")


@dataclass
class LitScope:
    """文献层运行计划（字段与 `scope.RunScope.to_dict` 同形，追加 ledger/orphans）。"""

    mode: str
    requested: str | None
    to_process: list[src.LitSource] = field(default_factory=list)
    skipped: list[tuple[str, str]] = field(default_factory=list)
    rejected: list[Reject] = field(default_factory=list)
    new: list[str] = field(default_factory=list)
    rerun: list[str] = field(default_factory=list)
    orphans: list[tuple[str, str]] = field(default_factory=list)
    ledgers: dict[str, src.Ledger] = field(default_factory=dict)
    manifest_rows: int = 0
    layer_rows: int = 0
    by_disease: dict[str, int] = field(default_factory=dict)
    error: str | None = None

    @property
    def corpus_ids(self) -> list[str]:
        return [doc.corpus_id for doc in self.to_process]

    def to_dict(self) -> dict[str, Any]:
        return {
            "requested": self.requested, "mode": self.mode,
            "to_process": self.corpus_ids,
            "skipped": [{"corpus_id": cid, "reason": why} for cid, why in self.skipped],
            "new": list(self.new), "rerun": list(self.rerun),
            "failed": [r.to_dict() for r in self.rejected],
            "orphans": [{"corpus_id": cid, "reason": why} for cid, why in self.orphans],
            "ledger": {L: {"path": l.rel_path, "sha256": l.sha256, "rows": l.rows}
                       for L, l in self.ledgers.items()},
            "manifest_rows": self.manifest_rows, "layer_rows": self.layer_rows,
            "by_disease": dict(sorted(self.by_disease.items())),
        }


# ---------------------------------------------------------------- 账本读取


def load_manifest_rows(chunk_root: Path | None = None) -> list[dict[str, Any]]:
    """读 A13（只读）；返回全量行，供增量判定与孤儿检测。"""
    root = Path(chunk_root) if chunk_root else None
    path = store.default_path(root)
    if root is not None:
        layout = store.check_layout(root)      # 只认 chunk/manifest.jsonl（旧布局拒绝）
        if layout:
            raise ScopeError(layout)
    try:
        return [dict(row) for row in store.read(path)]
    except (json.JSONDecodeError, OSError) as exc:  # 账本损坏不应静默
        raise ScopeError(f"读取 chunk/manifest.jsonl 失败：{exc}") from exc


def _layer_rows(rows: list[dict[str, Any]], active: tuple[str, ...]) -> dict[str, dict[str, Any]]:
    """只比较实际扫描层，避免把未扫描层的已登记文章列为孤立条目。"""
    return {str(r.get("corpus_id")): r
            for r in rows if str(r.get("layer") or "").upper() in active}


# ---------------------------------------------------------------- 范围解析


def _pick_mode(*, corpus: str | None, group: str | None, new_only: bool,
               changed_only: bool, all_docs: bool) -> tuple[str, str | None]:
    chosen = [flag for flag, on in (("corpus", bool(corpus)), ("group", bool(group)),
                                    ("new-only", new_only), ("changed-only", changed_only),
                                    ("all", all_docs)) if on]
    if len(chosen) > 1:
        raise ScopeError(f"范围参数互斥，同时给出：{', '.join(chosen)}")
    mode = chosen[0] if chosen else "all"
    return mode, (corpus or group or (None if mode == "all" else mode))


def _judge(doc: src.LitSource, row: dict[str, Any] | None, *,
           mode: str, skip_ready: bool, force: bool) -> tuple[str, str]:
    """单篇裁决 → (决定, 原因)；决定 ∈ {process, skip}。"""
    if row is None:
        if mode == "new-only":
            return "process", "new"
        if mode == "changed-only":
            return "process", "not_in_manifest"
        return "process", "new"
    same_sha = str(row.get("input_sha256") or "") == doc.sha256
    ready = str(row.get("chunk_status") or "") == "ready"
    applied = bool(row.get("a11_sha256"))
    if mode == "new-only":
        return "skip", "in_manifest"
    if mode == "changed-only":
        return ("skip", "unchanged") if same_sha else ("process", "changed")
    if ready and same_sha and applied and skip_ready and not force:
        return "skip", "ready+unchanged"
    if not same_sha:
        return "process", "changed"
    if not ready:
        return "process", f"retry:{row.get('chunk_status') or 'pending'}"
    return "process", "a11_missing"


def resolve(*, corpus: str | None = None, group: str | None = None,
            new_only: bool = False, changed_only: bool = False,
            all_docs: bool = False, ingest_root: Path | None = None,
            manifest_path: Path | None = None, chunk_root: Path | None = None,
            chunk_rows: list[dict[str, Any]] | None = None,
            skip_ready: bool = True, force: bool = False,
            layers: tuple[str, ...] = LAYER_LIST) -> LitScope:
    """解析文献层范围 → LitScope（纯内存，不写盘）。"""
    mode, requested = _pick_mode(corpus=corpus, group=group, new_only=new_only,
                                 changed_only=changed_only, all_docs=all_docs)
    active: tuple[str, ...] = layers
    if group:
        grp = str(group).strip()
        active = tuple(L for L, g in src.GROUPS.items() if g == grp)
        if not active:
            raise ScopeError(f"未知文献组：{group}（仅 {sorted(src.GROUPS.values())}）")

    rows_all = chunk_rows if chunk_rows is not None else load_manifest_rows(chunk_root)
    rows = _layer_rows(rows_all, active)
    docs, issues, ledgers = src.scan(active, root=ingest_root, manifest_path=manifest_path)

    scope = LitScope(mode=mode, requested=requested, ledgers=ledgers,
                     manifest_rows=len(rows_all), layer_rows=len(rows))

    # 拒收：三码 + 责任动作 + 「账本已 ready」标记
    for issue in issues:
        row = rows.get(issue.corpus_id) if issue.corpus_id else None
        stale = bool(row) and str(row.get("chunk_status") or "") == "ready"
        scope.rejected.append(Reject(rel_path=issue.rel_path, code=issue.code,
                                     detail=issue.detail, corpus_id=issue.corpus_id,
                                     stale_ready=stale))
    if issues:
        scope.error = "; ".join(str(i) for i in issues[:3])

    for doc in docs:
        if mode == "corpus" and doc.corpus_id != corpus:
            scope.skipped.append((doc.corpus_id, "explicit_scope"))
            continue
        decision, why = _judge(doc, rows.get(doc.corpus_id), mode=mode,
                               skip_ready=skip_ready, force=force)
        if decision == "skip":
            scope.skipped.append((doc.corpus_id, why))
            continue
        scope.to_process.append(doc)
        if why == "new":
            scope.new.append(doc.corpus_id)
        else:                       # changed / retry / not_in_manifest → 计为 rerun（对齐 scope.py）
            scope.rerun.append(doc.corpus_id)

    # 疾病分组（只用于计划展示/路由核对；疾病不进 A11/A13，见 字段契约）
    for doc in scope.to_process:
        key = doc.primary_disease or "(unknown)"
        scope.by_disease[key] = scope.by_disease.get(key, 0) + 1

    # 孤儿：A13 有 L5/L6 行，但台账/拒收清单里都不再出现（来源已归档或台账被删）
    known = {d.corpus_id for d in docs} | {r.corpus_id for r in scope.rejected if r.corpus_id}
    for cid, row in rows.items():
        if cid not in known:
            scope.orphans.append((cid, f"not_in_ledger:a13_status={row.get('chunk_status')}"))
    return scope


# ---------------------------------------------------------------- 计划输出


def format_plan(scope: LitScope, *, limit: int = 20) -> str:
    """人类可读计划（先看计划，再决定是否进 ① 解析）。"""
    head = (f"[plan] mode={scope.mode} requested={scope.requested} "
            f"to_process={len(scope.to_process)} to_skip={len(scope.skipped)} "
            f"rejected={len(scope.rejected)} orphans={len(scope.orphans)}")
    lines = [head]
    for layer, led in sorted(scope.ledgers.items()):
        lines.append(f"  ledger {layer} rows={led.rows} sha={led.sha256[:12]}… path={led.rel_path}")
    l56 = scope.layer_rows
    lines.append(f"  manifest 总账 {scope.manifest_rows} 行，其中 L5/L6 {l56} 行（L1–L4 不参与本次判定）")
    if scope.by_disease:
        pairs = sorted(scope.by_disease.items(), key=lambda kv: (-kv[1], kv[0]))
        lines.append("  by_disease " + " ".join(f"{d}={n}" for d, n in pairs))
    for doc in scope.to_process[:limit]:
        why = "new" if doc.corpus_id in scope.new else "rerun"
        lines.append(f"  process  {doc.corpus_id}  reason={why}  lines={doc.line_count}")
    if len(scope.to_process) > limit:
        lines.append(f"  ... 另有 {len(scope.to_process) - limit} 篇待处理（--limit 调整）")
    for cid, why in scope.skipped[:limit]:
        lines.append(f"  skip     {cid}  reason={why}")
    for rej in scope.rejected[:limit]:
        lines.append(f"  rejected {rej}")
    if len(scope.rejected) > limit:
        lines.append(f"  ... 另有 {len(scope.rejected) - limit} 条拒收（--limit 调整）")
    for cid, why in scope.orphans[:limit]:
        lines.append(f"  orphan   {cid}  reason={why} → cleanup_L5_L6")
    return "\n".join(lines)


def exit_code(scope: LitScope) -> int:
    return 1 if (scope.rejected or scope.orphans) else 0


# ---------------------------------------------------------------- CLI


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="python -m tools.chunk.L5_6.scope_L5_L6",
        description="选篇：L5/L6 文献范围解析 + 增量判定（只读，不写盘）")
    g = p.add_mutually_exclusive_group()
    g.add_argument("--corpus", help="单个 corpus_id（如 L6-LIT-PMC0000000）")
    g.add_argument("--group", help="文献组（l5_literature / l6_literature）")
    g.add_argument("--new-only", action="store_true", help="只处理 A13 无行的新篇")
    g.add_argument("--changed-only", action="store_true", help="只处理指纹变化的篇")
    g.add_argument("--all", dest="all_docs", action="store_true", help="全部（默认）：new+rerun")
    p.add_argument("--force", action="store_true", help="忽略 ready+unchanged，强制全跑")
    p.add_argument("--json", action="store_true", help="输出 JSON 计划（供报告/CI 消费）")
    p.add_argument("--limit", type=int, default=20, help="明细打印条数上限（默认 20）")
    p.add_argument("--root", help="corpus/ingest 目录（默认取 corpus_config）")
    p.add_argument("--manifest", help="A1 docs/MANIFEST.json（默认取 corpus_config）")
    p.add_argument("--chunk-root", help="chunk 产物根（默认 chunk_config.paths.chunk_root）")
    p.add_argument("--layer", choices=LAYER_LIST, action="append",
                   help="只处理某层（可重复；默认 L5+L6）")
    return p


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        scope = resolve(
            corpus=args.corpus, group=args.group, new_only=args.new_only,
            changed_only=args.changed_only, all_docs=args.all_docs,
            ingest_root=Path(args.root) if args.root else None,
            manifest_path=Path(args.manifest) if args.manifest else None,
            chunk_root=Path(args.chunk_root) if args.chunk_root else None,
            force=args.force,
            layers=tuple(args.layer or LAYER_LIST),
        )
    except ScopeError as exc:
        print(f"[usage] {exc}", file=sys.stderr)
        return 2
    if args.json:
        print(json.dumps(scope.to_dict(), ensure_ascii=False, indent=2))
    else:
        print(format_plan(scope, limit=args.limit))
        if scope.error:
            print(f"  error    {scope.error}")
    return exit_code(scope)


if __name__ == "__main__":
    raise SystemExit(main())
