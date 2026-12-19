#!/usr/bin/env python3
"""hashchain.py — 哈希链：只计算、写回、巡检。

四种哈希都是文件字节 sha256。正常 ①–⑤ 不调用 refresh。
"""
from __future__ import annotations

import argparse
import json
import os
import shutil
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Iterable

from tools.chunk.manifest import store
from tools.chunk.qa import apply as ap
from tools.chunk.qa import ledger as lg

Row = dict[str, Any]
_TZ = timezone(timedelta(hours=8))
_REVIEW = ("review_unknown", "review_body", "review_final")
VERSION_KEYS = (
    "corpus_id", "source_path", "input_sha256", "version_id",
    "source_sha256", "baseline_sha256", "final_sha256", "note",
)


class HashChainError(ValueError):
    """哈希对不上，或刷新参数不在已有版本里。不改数据来凑通过。"""


def version_path(a11: Path) -> Path:
    name = Path(a11).name
    if not name.endswith(".blocks.jsonl"):
        raise HashChainError(f"A11 文件名不是 {{stem}}.blocks.jsonl: {name}")
    return Path(a11).with_name(name[: -len(".blocks.jsonl")] + ".version.jsonl")


def read_versions(a11: Path) -> list[Row]:
    path = version_path(a11)
    if not path.exists():
        return []
    rows: list[Row] = []
    for lineno, line in enumerate(path.read_text(encoding="utf-8").splitlines(), start=1):
        if not line.strip():
            continue
        try:
            rows.append(json.loads(line))
        except json.JSONDecodeError as exc:
            raise HashChainError(f"版本记录非法 JSON: {path}:{lineno}") from exc
    return rows


def write_versions(a11: Path, rows: Iterable[Row]) -> None:
    path = version_path(a11)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    with tmp.open("w", encoding="utf-8", newline="\n") as handle:
        for row in rows:
            handle.write(json.dumps(row, ensure_ascii=False) + "\n")
        handle.flush()
        os.fsync(handle.fileno())
    os.replace(tmp, path)


def _version_id(corpus_id: str, taken: set[str]) -> str:
    stamp = datetime.now(_TZ).strftime("%Y%m%dT%H%M%S")
    base = f"{corpus_id}:{stamp}+08:00"
    vid = base
    n = 2
    while vid in taken:
        vid = f"{base}:{n}"
        n += 1
    return vid


def _dir_name(version_id: str) -> str:
    return version_id.replace(":", "_").replace("+", "_")


def _version_dir(chunk_root: Path, corpus_id: str, version_id: str) -> Path:
    return Path(chunk_root) / "versions" / corpus_id / _dir_name(version_id)


def _copy(src: Path, dest: Path) -> None:
    dest.parent.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(src, dest)


def latest_version(a11: Path) -> Row:
    rows = read_versions(a11)
    if not rows:
        raise HashChainError(f"没有版本记录: {version_path(a11)}")
    return rows[-1]


def baseline_pointer(a11: Path) -> str:
    value = str(latest_version(a11).get("baseline_sha256") or "")
    if not value:
        raise HashChainError("版本记录没有 baseline_sha256")
    return value


def final_pointer(a11: Path) -> str:
    value = str(latest_version(a11).get("final_sha256") or "")
    if not value:
        raise HashChainError("版本记录没有 final_sha256")
    return value


def ensure_file(path: Path) -> None:
    if not Path(path).exists():
        lg.write_ledger(path, [])


def open_baseline(a11: Path, *, corpus_id: str, source_path: str, input_sha256: str,
                  chunk_root: Path, note: str = "parse") -> Row:
    """① 解析落盘后：备份基准 A11，记下 baseline。source 指向上一版 final，首版为空。"""
    rows = read_versions(a11)
    source = str(rows[-1].get("final_sha256") or "") if rows else ""
    baseline = store.sha256_file(a11)
    vid = _version_id(corpus_id, {str(row.get("version_id")) for row in rows})
    _copy(a11, _version_dir(chunk_root, corpus_id, vid) / "baseline.blocks.jsonl")
    row = {
        "corpus_id": corpus_id, "source_path": source_path, "input_sha256": input_sha256,
        "version_id": vid, "source_sha256": source, "baseline_sha256": baseline,
        "final_sha256": "", "note": note,
    }
    rows.append(row)
    write_versions(a11, rows)
    return row


def seal_ledger(path: Path, blocks_sha256: str) -> str:
    """把已算好的指针写入每行，再按 canonical 重算 ledger_sha256。返回文件字节哈希。"""
    sealed: list[Row] = []
    for row in lg.read_ledger(path):
        item = {k: v for k, v in row.items() if k != "ledger_sha256"}
        item["blocks_sha256"] = blocks_sha256
        item["ledger_sha256"] = lg.row_sha256(item)
        sealed.append(item)
    lg.write_ledger(path, sealed)
    return store.sha256_file(path)


def _upstream_of(row: Row, upstream: list[Row]) -> str | None:
    start, end = int(row["line_start"]), int(row["line_end"])
    exact = [r for r in upstream
             if int(r["line_start"]) == start and int(r["line_end"]) == end]
    if exact:
        exact.sort(key=lambda r: (lg.STAGE_RANK.get(str(r["stage"]), 9), str(r["review_id"])))
        return str(exact[0].get("ledger_sha256") or "") or None
    containers = [r for r in upstream
                  if int(r["line_start"]) <= start and end <= int(r["line_end"])]
    if not containers:
        return None
    containers.sort(key=lambda r: (int(r["line_end"]) - int(r["line_start"]),
                                   lg.STAGE_RANK.get(str(r["stage"]), 9)))
    return str(containers[0].get("ledger_sha256") or "") or None


def seal_first_pass(paths: dict[str, Path], baseline_sha256: str) -> None:
    """② 记账之后：unknown / body 行写入基准指针并算行哈希。不改 A11。"""
    for stage in ("review_unknown", "review_body"):
        ensure_file(paths[stage])
        seal_ledger(paths[stage], baseline_sha256)


def seal_final_ledger(paths: dict[str, Path], baseline_sha256: str) -> None:
    """③ 记账之后：终审行抄上游已算好的 ledger_sha256，再算本行哈希。"""
    ensure_file(paths["review_final"])
    upstream: list[Row] = []
    for stage in ("review_unknown", "review_body"):
        upstream.extend(lg.read_ledger(paths[stage]))
    rows = lg.read_ledger(paths["review_final"])
    pending: list[Row] = []
    for row in rows:
        item = {k: v for k, v in row.items() if k != "ledger_sha256"}
        item["upstream_ledger_sha256"] = _upstream_of(item, upstream)
        pending.append(item)
    lg.write_ledger(paths["review_final"], pending)
    seal_ledger(paths["review_final"], baseline_sha256)


def seal_a11(a11: Path, *, chunk_root: Path) -> str:
    """④ 放回结束后封口：当前文件字节写入 final_sha256，并备份封口文件。baseline 不动。"""
    rows = read_versions(a11)
    if not rows:
        raise HashChainError("没有版本记录，不能封口")
    if str(rows[-1].get("final_sha256") or ""):
        raise HashChainError("本版已经封口")
    digest = store.sha256_file(a11)
    rows[-1]["final_sha256"] = digest
    write_versions(a11, rows)
    _copy(a11, _version_dir(chunk_root, str(rows[-1]["corpus_id"]),
                            str(rows[-1]["version_id"])) / "final.blocks.jsonl")
    return digest


def seal_guard(path: Path, final_sha256: str) -> str:
    # review_guard 行上的 blocks_sha256 等于终版 A11，其它 review 行等于解析基准。
    ensure_file(path)
    return seal_ledger(path, final_sha256)


def file_refs(corpus_id: str, paths: dict[str, Path], *, chunk_root: Path) -> list[Row]:
    refs: list[Row] = []
    for stage, path in paths.items():
        path = Path(path)
        if not path.exists():
            raise HashChainError(f"账本文件不存在: {path}")
        refs.append({"ledger_id": f"{corpus_id}:{stage}",
                     "sha256": store.sha256_file(path),
                     "path": store.relative(path, chunk_root)})
    return sorted(refs, key=lambda item: item["ledger_id"])


def pointers(a11: Path, paths: dict[str, Path], *, chunk_root: Path, corpus_id: str) -> Row:
    """总账要抄的指针。a11_sha256 在封口前为空，不拿当前文件字节冒充终版。"""
    version = latest_version(a11)
    final = str(version.get("final_sha256") or "") or None
    return {
        "blocks_sha256": str(version.get("baseline_sha256") or ""),
        "a11_sha256": final,
        "ledgers": file_refs(corpus_id, paths, chunk_root=chunk_root),
    }


def inspect(*, a11: Path, paths: dict[str, Path], manifest_row: Row) -> None:
    """只认最新一版且 final 已写入。失败抛错，不改文件。"""
    rows = read_versions(a11)
    if not rows or not str(rows[-1].get("final_sha256") or ""):
        raise HashChainError("最新一版尚未写入 final_sha256")
    version = rows[-1]
    baseline = str(version["baseline_sha256"])
    final = str(version["final_sha256"])
    problems: list[str] = []
    file_sha = store.sha256_file(a11)
    if not (file_sha == str(manifest_row.get("a11_sha256") or "") == final):
        problems.append("当前 A11 文件字节、总账 a11_sha256、final_sha256 不一致")
    if str(manifest_row.get("blocks_sha256") or "") != baseline:
        problems.append("总账 blocks_sha256 不等于 baseline_sha256")
    by_id: dict[str, Row] = {}
    by_stage: dict[str, list[Row]] = {}
    refs = {str(item.get("ledger_id")): str(item.get("sha256"))
            for item in (manifest_row.get("ledgers") or [])}
    for stage, path in paths.items():
        path = Path(path)
        if not path.exists():
            problems.append(f"账本文件不存在: {stage}")
            by_stage[stage] = []
            continue
        got = store.sha256_file(path)
        if got != refs.get(f"{manifest_row.get('corpus_id')}:{stage}"):
            problems.append(f"{stage} 文件字节不等于 ledgers[].sha256")
        ledgers = lg.read_ledger(path)
        by_stage[stage] = ledgers
        expect = final if stage == "review_guard" else baseline
        for row in ledgers:
            by_id[str(row.get("review_id"))] = row
            if str(row.get("blocks_sha256") or "") != expect:
                problems.append(f"{stage} {row.get('review_id')} blocks_sha256 不等于"
                                f"{'终版' if stage == 'review_guard' else '基准'}")
            if str(row.get("ledger_sha256") or "") != lg.row_sha256(row):
                problems.append(f"{stage} {row.get('review_id')} ledger_sha256 与 canonical 不一致")
    for block in ap.read_rows(a11):
        prov = block.get("provenance") or None
        if not prov:
            continue
        src = by_id.get(str(prov.get("review_id")))
        stage = str((src or {}).get("stage") or prov.get("ledger") or "")
        # review_guard 不放回。它的 blocks_sha256 已是终版文件字节；
        # 再把该行 ledger_sha256 写进这份文件，两边互相包含，无法相等。
        if stage == "review_guard":
            if src is None:
                problems.append(f"A11 provenance 对不上台账行 {prov.get('review_id')}")
            continue
        if src is None or str(src.get("ledger_sha256")) != str(prov.get("ledger_sha256")):
            problems.append(f"A11 provenance 对不上台账行 {prov.get('review_id')}")
    first = by_stage.get("review_unknown", []) + by_stage.get("review_body", [])
    known = {str(row.get("ledger_sha256")) for row in first}
    for row in by_stage.get("review_final", []):
        upstream = row.get("upstream_ledger_sha256")
        if upstream and str(upstream) not in known:
            problems.append(f"终审 {row.get('review_id')} 的 upstream_ledger_sha256 对不上上游行")
    if problems:
        raise HashChainError("；".join(problems))


def _ledger_sig(rows: list[Row] | None) -> list[tuple[str, str]]:
    return sorted((str(item.get("ledger_id")), str(item.get("sha256")))
                  for item in (rows or []))


def _manifest_hashes_differ(before: Row, updated: Row) -> bool:
    return (str(before.get("blocks_sha256") or "") != str(updated.get("blocks_sha256") or "")
            or str(before.get("a11_sha256") or "") != str(updated.get("a11_sha256") or "")
            or _ledger_sig(before.get("ledgers")) != _ledger_sig(updated.get("ledgers")))


def _known_hashes(rows: list[Row]) -> set[str]:
    found: set[str] = set()
    for row in rows:
        for key in ("baseline_sha256", "final_sha256"):
            value = str(row.get(key) or "")
            if value:
                found.add(value)
    return found


def _restore(path: Path, blob: bytes | None) -> None:
    if blob is None:
        if path.exists():
            path.unlink()
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(blob)


def refresh(*, a11: Path, paths: dict[str, Path], manifest_path: Path,
            source_sha256: str, chunk_root: Path) -> Row:
    """高权限重置：校验 source_sha256 后按当前账本重写哈希。对不上就退出，不写新版。"""
    versions = read_versions(a11)
    if source_sha256 not in _known_hashes(versions):
        raise HashChainError(
            "source_sha256 对不上任何已有版本的 baseline_sha256 或 final_sha256")
    for path in paths.values():
        if not Path(path).exists():
            raise HashChainError(f"账本文件不存在: {path}")
    manifest = store.read(manifest_path)
    corpus_id = str(versions[-1]["corpus_id"])
    before = next((row for row in manifest if str(row.get("corpus_id")) == corpus_id), None)
    if before is None:
        raise HashChainError(f"总账没有 {corpus_id}")
    prev = (str(versions[-1].get("source_sha256") or ""),
            str(versions[-1].get("baseline_sha256") or ""),
            str(versions[-1].get("final_sha256") or ""))
    snap_a11 = Path(a11).read_bytes()
    snap_ledgers = {stage: Path(path).read_bytes() for stage, path in paths.items()}
    vpath = version_path(a11)
    snap_version = vpath.read_bytes() if vpath.exists() else None
    baseline = store.sha256_file(a11)
    vid = _version_id(corpus_id, {str(row.get("version_id")) for row in versions})
    backup = _version_dir(chunk_root, corpus_id, vid)
    _copy(a11, backup / "baseline.blocks.jsonl")
    wrote_manifest = False
    try:
        for stage in ("review_unknown", "review_body"):
            seal_ledger(paths[stage], baseline)
        upstream: list[Row] = []
        for stage in ("review_unknown", "review_body"):
            upstream.extend(lg.read_ledger(paths[stage]))
        finals: list[Row] = []
        for row in lg.read_ledger(paths["review_final"]):
            item = {k: v for k, v in row.items() if k != "ledger_sha256"}
            item["blocks_sha256"] = baseline
            item["upstream_ledger_sha256"] = _upstream_of(item, upstream)
            item["ledger_sha256"] = lg.row_sha256(item)
            finals.append(item)
        lg.write_ledger(paths["review_final"], finals)
        by_id = {str(row["review_id"]): row for stage in _REVIEW
                 for row in lg.read_ledger(paths[stage])}
        blocks = ap.read_rows(a11)
        for block in blocks:
            prov = block.get("provenance")
            if not prov:
                continue
            src = by_id.get(str(prov.get("review_id")))
            if src is None:
                continue
            block["provenance"] = {**prov, "ledger_sha256": src["ledger_sha256"]}
        ap.write_rows(a11, blocks)
        final = store.sha256_file(a11)
        seal_guard(paths["review_guard"], final)
        updated = dict(before)
        updated["blocks_sha256"] = baseline
        updated["a11_sha256"] = final
        updated["ledgers"] = file_refs(corpus_id, paths, chunk_root=chunk_root)
        fresh = (source_sha256, baseline, final)
        if fresh == prev:
            # 版本三元组没变就不追加版本。已封口的 A11 与账本留下：
            # 退回会把 review_guard 的 blocks_sha256 从终版改回刷新前的字节。
            shutil.rmtree(backup, ignore_errors=True)
            if _manifest_hashes_differ(before, updated):
                merged = store.merge(manifest, [updated])
                store.write(manifest_path, merged, expected_rows=len(manifest))
                wrote_manifest = True
            inspect(a11=a11, paths=paths, manifest_row=updated)
            return {"recorded": False, "version_id": ""}
        _copy(a11, backup / "final.blocks.jsonl")
        versions.append({
            "corpus_id": corpus_id,
            "source_path": versions[-1].get("source_path") or before.get("input_path"),
            "input_sha256": versions[-1].get("input_sha256") or before.get("input_sha256"),
            "version_id": vid, "source_sha256": source_sha256,
            "baseline_sha256": baseline, "final_sha256": final, "note": "refresh",
        })
        write_versions(a11, versions)
        merged = store.merge(manifest, [updated])
        store.write(manifest_path, merged, expected_rows=len(manifest))
        wrote_manifest = True
        inspect(a11=a11, paths=paths, manifest_row=updated)
        return {"recorded": True, "version_id": vid,
                "source_sha256": source_sha256, "baseline_sha256": baseline,
                "final_sha256": final}
    except Exception:
        _restore(a11, snap_a11)
        for stage, blob in snap_ledgers.items():
            _restore(Path(paths[stage]), blob)
        _restore(vpath, snap_version)
        shutil.rmtree(backup, ignore_errors=True)
        if wrote_manifest:
            store.write(manifest_path, manifest, expected_rows=len(manifest))
        raise


def _paths_for(a11: Path) -> dict[str, Path]:
    stem = Path(a11).name[: -len(".blocks.jsonl")]
    return {stage: Path(a11).with_name(lg.ledger_filename(stem, stage)) for stage in lg.STAGES}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="python -m tools.chunk.qa.hashchain",
        description="高权限哈希重置，不在正常 ①–⑤ 中。"
                    "建议传入该篇版本记录里已经出现过的 baseline_sha256 或 final_sha256；"
                    "对不上则拒绝且不写新版。"
                    "review_guard 行上的 blocks_sha256 等于终版 A11，其它 review 行等于解析基准。")
    parser.add_argument("--source-sha256", required=True,
                        help="该篇版本记录里已经出现过的 baseline_sha256 或 final_sha256")
    parser.add_argument("--corpus", required=True, help="要重置的 corpus_id")
    parser.add_argument("--chunk-root", help="chunk 目录，默认 chunk_config")
    args = parser.parse_args(argv)
    from tools.chunk import config as cc

    chunk_root = Path(args.chunk_root) if args.chunk_root else cc.chunk_root()
    manifest_path = store.default_path(chunk_root)
    manifest = store.read(manifest_path)
    row = next((item for item in manifest if str(item.get("corpus_id")) == args.corpus), None)
    if row is None:
        print(f"总账没有 {args.corpus}", file=sys.stderr)
        return 2
    a11 = chunk_root / str(row.get("blocks_path") or "")
    if not a11.is_file():
        print(f"缺 A11：{a11}", file=sys.stderr)
        return 2
    try:
        result = refresh(a11=a11, paths=_paths_for(a11), manifest_path=manifest_path,
                         source_sha256=str(args.source_sha256), chunk_root=chunk_root)
    except HashChainError as exc:
        print(str(exc), file=sys.stderr)
        return 1
    if result["recorded"]:
        print(f"已记新版 {result['version_id']}")
    else:
        print("哈希未变，不记新版")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
