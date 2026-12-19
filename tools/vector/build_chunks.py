#!/usr/bin/env python3
"""build_chunks — 从 A11 结构切 + 打包，写出 text_chunk / knowledge_unit。

范围互斥（必选其一）：
  --all              总账全部篇目
  --group <group>    按 ingest 组（如 l1_physiology、l5_literature）
  --new-only         增量（new_one）：尚未在 vector/manifest.jsonl 登记的篇
  --corpus <id>      单篇调试

正式建库和更新加 --require-ready。默认 dry-run（只打印计划与块数）；--apply 才写 vector/。
不改 corpus/、chunk/。本轮不调 LLM 摘要。
"""
from __future__ import annotations

import argparse
import hashlib
import json
import shutil
import sys
import tempfile
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from tools.corpus.config import TEXTBOOK_REVISION  # noqa: E402
from tools.vector.scope import (  # noqa: E402
    ScopeError,
    VectorDoc,
    file_sha256,
    format_plan,
    read_jsonl,
    resolve,
)
from tools.vector.abstract import fill_extracted_documents  # noqa: E402
from tools.vector.structure import build_structure  # noqa: E402
from tools.vector.pack import profile_for_layer  # noqa: E402
from tools.vector.payload import PayloadIndex, attach  # noqa: E402


def _load_lines(path: Path) -> tuple[list[str], str]:
    raw = path.read_bytes()
    return raw.decode("utf-8").splitlines(), hashlib.sha256(raw).hexdigest()


def _parse_blocks(lines: list[str], *, require_ready: bool) -> list[dict]:
    rows = []
    for line in lines:
        if not line.strip():
            continue
        row = json.loads(line)
        kind = row.get("content_type")
        if require_ready and kind in ("need_human", "unknown_need_review"):
            raise ValueError(f"A11 第 {row.get('line_start')} 行仍为 {kind}，请先完成区块裁决")
        if kind in ("heading", "body", "table"):
            rows.append(row)
    return rows


def validate_chunks(chunks: list[dict]) -> None:
    """目录标题不能代替原文。整篇不可检索时，在覆盖任何制品前停止。"""
    if not chunks:
        raise ValueError("无可检索正文或表格，请核对分块类型、离题判定和叶子排除规则")
    for i, row in enumerate(chunks):
        text = row.get("text")
        if not isinstance(text, str) or not text.strip():
            raise ValueError(f"第 {i} 块无可检索正文，不能仅用标题建索引")


def slice_one(doc: VectorDoc, *, depth: int = 4, inherit: dict, require_ready: bool = False) -> dict:
    """对一篇跑结构切+打包，并附上 A2/A3 继承字段。"""
    if require_ready:
        if doc.chunk_status != "ready":
            raise ValueError(f"A13 chunk_status={doc.chunk_status!r}，需完成出门和 QA")
        if doc.blocked_reason not in (None, ""):
            raise ValueError(f"A13 blocked_reason={doc.blocked_reason!r}，请核对质检阻塞原因")
    if not doc.input_path.is_file():
        raise FileNotFoundError(f"ingest 不存在: {doc.input_path}")
    if not doc.blocks_path.is_file():
        raise FileNotFoundError(f"A11 不存在: {doc.blocks_path}")
    lines, input_sha = _load_lines(doc.input_path)
    if require_ready and input_sha != doc.input_sha256:
        raise ValueError("A13 input_sha256 缺失或与正文不符，请核对版本并重新分块质检")
    block_lines, a11_sha = _load_lines(doc.blocks_path)
    if require_ready and a11_sha != doc.a11_sha256:
        raise ValueError("A13 a11_sha256 缺失或与终版 A11 不符，请核对放回和质检")
    blocks = _parse_blocks(block_lines, require_ready=require_ready)
    del block_lines
    profile = profile_for_layer(doc.layer)
    result = build_structure(
        doc.corpus_id, lines, blocks, depth=depth, profile=profile
    )
    result["input_sha256"] = input_sha
    result["a11_sha256"] = a11_sha
    validate_chunks(result["chunks"])
    result["chunks"] = [attach(row, inherit) for row in result["chunks"]]
    result["units"] = [attach(row, inherit) for row in result["units"]]
    # document 根 extracted 不调模型：篇名 + 子标题，wiki 未跑时 L0 目录也有标题
    fill_extracted_documents(result["units"])
    return result


def artifact_relpaths(group: str, corpus_id: str) -> tuple[str, str]:
    """相对 vector/：text|unit/<组>/{corpus_id}.jsonl，对齐 chunk/segment/<组>/。"""
    if not group or group in (".", "..") or "/" in group or "\\" in group:
        raise ValueError(f"非法 group: {group!r}")
    if not corpus_id or corpus_id in (".", "..") or "/" in corpus_id or "\\" in corpus_id:
        raise ValueError(f"非法 corpus_id: {corpus_id!r}")
    return (
        f"text/{group}/{corpus_id}.jsonl",
        f"unit/{group}/{corpus_id}.jsonl",
    )


def _write_rows(path: Path, rows) -> None:
    with path.open("w", encoding="utf-8") as fh:
        for row in rows:
            fh.write(json.dumps(row, ensure_ascii=False) + "\n")


def upsert_manifest(manifest_path: Path, row: dict) -> None:
    """嵌入和索引共用。单篇账本先写临时文件，再替换正式文件。"""
    manifest_path.parent.mkdir(parents=True, exist_ok=True)
    existing = {r["corpus_id"]: r for r in read_jsonl(manifest_path) if r.get("corpus_id")}
    existing[row["corpus_id"]] = row
    with tempfile.TemporaryDirectory(dir=manifest_path.parent) as tmp:
        staged = Path(tmp) / "manifest"
        _write_rows(staged, (existing[cid] for cid in sorted(existing)))
        staged.replace(manifest_path)


def _same_units(path: Path, units: list[dict]) -> bool:
    """允许 Wiki 生成摘要，但节点、继承字段与成员关系须完全一致。"""
    try:
        saved = read_jsonl(path)
    except ValueError:
        return False
    if len(saved) != len(units):
        return False
    for old, fresh in zip(saved, units):
        if old == fresh:
            continue
        if not isinstance(old, dict):
            return False
        text = old.get("unit_abstract")
        if not isinstance(text, str) or old.get("content_hash") != hashlib.sha256(text.encode()).hexdigest():
            return False
        source = old.get("abstract_source")
        if source == "generated":
            if not text.strip():
                return False
        elif text != fresh["unit_abstract"] or source != fresh["abstract_source"]:
            return False
        if old != {**fresh, "unit_abstract": text, "abstract_source": source,
                   "content_hash": old["content_hash"]}:
            return False
    return True


def _publish(files: list[tuple[Path, Path]]) -> None:
    """单写入进程。先备份全部旧件，账本最后替换，普通写入异常时按逆序还原。"""
    backups = {}
    for staged, target in files:
        target.parent.mkdir(parents=True, exist_ok=True)
        if target.is_file():
            backups[target] = staged.with_suffix(".previous")
            shutil.copy2(target, backups[target])
    written = []
    try:
        for staged, target in files:
            staged.replace(target)
            written.append(target)
    except BaseException:
        for target in reversed(written):
            if target in backups:
                backups[target].replace(target)
            else:
                target.unlink()
        raise


def write_outputs(doc, result: dict, vector_root: Path) -> bool:
    """预写单篇 text、unit 和账本。返回 False 表示已有等价制品，未写回。"""
    if file_sha256(doc.input_path) != result["input_sha256"]:
        raise ValueError("切片期间正文发生变化，停止写入")
    if file_sha256(doc.blocks_path) != result["a11_sha256"]:
        raise ValueError("切片期间 A11 发生变化，停止写入")
    text_rel, unit_rel = artifact_relpaths(doc.group, doc.corpus_id)
    text_path, unit_path = vector_root / text_rel, vector_root / unit_rel
    manifest = vector_root / "manifest.jsonl"
    rows = read_jsonl(manifest)
    existing = {r["corpus_id"]: r for r in rows}
    if len(rows) != len(existing):
        raise ValueError("切片账本含重复篇号，停止写入")
    vector_root.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=vector_root, prefix=".slice-") as tmp:
        stage = Path(tmp)
        text, unit, ledger = (stage / name for name in ("text", "unit", "manifest"))
        _write_rows(text, result["chunks"])
        row = {
            "corpus_id": doc.corpus_id, "layer": doc.layer, "group": doc.group,
            "text_path": text_rel, "text_sha256": file_sha256(text),
            "input_sha256": result["input_sha256"], "a11_sha256": result["a11_sha256"],
            "unit_path": unit_rel, "n_chunks": len(result["chunks"]), "n_units": len(result["units"]),
        }
        old = existing.get(doc.corpus_id, {})
        if (all(old.get(k) == v for k, v in row.items())
                and text_path.is_file() and file_sha256(text_path) == row["text_sha256"]
                and unit_path.is_file() and _same_units(unit_path, result["units"])):
            return False
        _write_rows(unit, result["units"])
        row["updated_at"] = datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds")
        existing[doc.corpus_id] = row
        _write_rows(ledger, (existing[cid] for cid in sorted(existing)))
        _publish([(text, text_path), (unit, unit_path), (ledger, manifest)])
    return True


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        description=(
            "0005 切片：结构切 + 叶子打包。范围互斥："
            "--all / --group / --new-only(new_one) / --corpus。"
            "默认 dry-run；--apply 写 vector/。"
        )
    )
    scope = p.add_mutually_exclusive_group(required=True)
    scope.add_argument("--all", action="store_true", help="总账全部篇目")
    scope.add_argument(
        "--group",
        metavar="GROUP",
        help="按 ingest 组，如 l1_physiology、l5_literature",
    )
    scope.add_argument(
        "--new-only",
        action="store_true",
        help="增量（new_one）：尚未在 vector/manifest.jsonl 登记的篇",
    )
    scope.add_argument("--corpus", metavar="ID", help="单篇调试")
    mode = p.add_mutually_exclusive_group()
    mode.add_argument("--dry-run", action="store_true", help="只出计划（默认）")
    mode.add_argument("--apply", action="store_true", help="写出 vector/text|unit 与账本")
    p.add_argument("--require-ready", action="store_true",
                   help="正式建库时逐篇检查 A13 放行状态、正文和终版 A11 指纹及未决区块")
    p.add_argument("--depth", type=int, default=4, choices=(3, 4))
    p.add_argument(
        "--repo",
        type=Path,
        default=None,
        help=argparse.SUPPRESS,  # 测试注入
    )
    return p


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    repo = args.repo or ROOT
    try:
        scope = resolve(
            all_docs=args.all,
            group=args.group,
            new_only=args.new_only,
            corpus=args.corpus,
            repo=repo,
        )
    except ScopeError as exc:
        print(f"[usage] {exc}", file=sys.stderr)
        return 2

    print(format_plan(scope))
    if args.require_ready:
        revision = repo / "corpus" / TEXTBOOK_REVISION
        if revision.exists() or revision.is_symlink():
            print("教材换版未完成，先在副本续跑 prepare_textbook --revision", file=sys.stderr)
            return 1
        if not scope.to_process and not scope.skipped:
            print("A13 未找到所选范围的篇目，请核对清单和选篇参数", file=sys.stderr)
            return 1
        if len(set(scope.corpus_ids)) != len(scope.to_process):
            print("A13 所选范围内 corpus_id 重复，停止切片", file=sys.stderr)
            return 1
    apply = bool(args.apply)
    vector_root = repo / "vector"
    index = PayloadIndex.load(repo)
    ok = 0
    fail = 0
    for doc in scope.to_process:
        try:
            inherit = index.for_corpus(doc.corpus_id)
            result = slice_one(doc, depth=args.depth, inherit=inherit, require_ready=args.require_ready)
            if apply:
                changed = write_outputs(doc, result, vector_root)
        except Exception as exc:  # noqa: BLE001 — CLI 汇总报错
            print(f"  fail     {doc.corpus_id}  {exc}", file=sys.stderr)
            fail += 1
            continue
        n_c, n_u = len(result["chunks"]), len(result["units"])
        if apply:
            action = "wrote" if changed else "unchanged"
            print(f"  {action:8} {doc.corpus_id}  chunks={n_c} units={n_u}")
        else:
            print(f"  dry-run  {doc.corpus_id}  chunks={n_c} units={n_u}")
        ok += 1
    print(f"[{'apply' if apply else 'dry-run'}] ok={ok} fail={fail}")
    return 1 if fail else 0


if __name__ == "__main__":
    sys.exit(main())
