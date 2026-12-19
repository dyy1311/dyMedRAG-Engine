"""按篇导出、核对待审表并合并终裁。仅在获得用户授权后传入 --agent。"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from tools.chunk import config
from tools.chunk.manifest import store
from tools.chunk.qa import apply as ap
from tools.chunk.qa import exit_gate as eg
from tools.corpus import config as corpus_config

FIELD = "final_human_decision"


def _reply(path: Path | None, original: dict) -> dict:
    if path is None:
        return {}
    if not path.is_file():
        raise ValueError("未找到回传文件")
    reply = eg._index_decisions(eg.read_table(path))
    if reply.keys() != original.keys():
        raise ValueError("回传区间与导出表不一致，请返回完整单篇文件")
    result = {}
    for key, row in reply.items():
        value = row.get(FIELD)
        if not isinstance(value, str) or {**row, FIELD: original[key][FIELD]} != original[key]:
            raise ValueError(f"第 {key[1]} 行回传字段异常，只能填写 {FIELD}")
        result[key] = value.strip()
    return result


def _run(args, chunk: Path, corpus: Path) -> int:
    cid = args.corpus
    path = eg.run_table_path(chunk, run_id=args.run_id)
    table = eg.read_table(path)
    original = eg._index_decisions([r for r in table if r["corpus_id"] == cid])
    if not original or any(r.get("run_id") != args.run_id or eg.is_historical_row(r)
                           for r in original.values()):
        raise ValueError("请核对运行号和篇号，未找到对应的带戳待审记录")
    manifest = store.default_path(chunk)
    entry, = [r for r in store.read(manifest) if r["corpus_id"] == cid]
    source = corpus / entry["input_path"]
    blocks = chunk / entry["blocks_path"]
    if (store.sha256_file(source) != entry["input_sha256"]
            or store.sha256_file(blocks) != entry["a11_sha256"]):
        raise ValueError("正文或 A11 与总账不符")
    expected = eg.need_human_records(
        ap.read_rows(blocks), corpus_id=cid, a11_sha256=entry["a11_sha256"],
        source_path=entry["input_path"], lines=source.read_text(encoding="utf-8-sig").splitlines(),
        run_id=args.run_id)
    current = eg._index_decisions(expected)
    if current.keys() != original.keys() or any(
        not eg._same_material(prev, current[key]) for key, prev in original.items()
    ):
        raise ValueError("待审区间或材料已变，请核对当前版本并重新生成待审表")
    if args.export:
        with args.export.open("x", encoding="utf-8") as out:
            for row in original.values():
                out.write(json.dumps(row, ensure_ascii=False) + "\n")
        print(f"{cid} exported={len(original)}")
        return 0

    user = _reply(args.user, original)
    agent = _reply(args.agent, original)
    allowed = eg.final_types()
    delegated = set()
    pending = 0
    for key, row in original.items():
        filled = row[FIELD].strip()
        human = user.get(key)
        if filled and human and filled != human:
            raise ValueError(f"第 {key[1]} 行用户裁决冲突，保留原表")
        value = filled or human
        if not value and agent.get(key):
            value = agent[key]
            delegated.add(key[1:])
        if not value:
            pending += 1
        elif value not in allowed:
            raise ValueError(f"第 {key[1]} 行须填写合法终态类型")
        else:
            row[FIELD] = value
    print(f"{cid} total={len(original)} human={len(original)-pending-len(delegated)} "
          f"agent={len(delegated)} pending={pending}")
    if pending:
        return 1
    if args.apply:
        eg._apply_human(table_path=path, manifest_path=manifest, chunk_root=chunk,
                        prepared=table, corpus_id=cid, agent_spans=delegated)
        print(f"请刷新版本：python -m tools.chunk.qa.hashchain "
              f"--source-sha256 {entry['a11_sha256']} --corpus {cid}")
    return 0


def main(argv: list[str] | None = None, *, chunk_root: Path | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--run-id", required=True, help="本次 QA 运行号")
    parser.add_argument("--corpus", required=True, help="单篇 corpus_id")
    parser.add_argument("--export", type=Path, help="导出单篇副本，不覆盖已有文件")
    parser.add_argument("--user", type=Path, help="用户回传的完整单篇副本")
    parser.add_argument("--agent", type=Path, help="用户已授权的 Agent 裁决副本，只补空白")
    parser.add_argument("--apply", action="store_true", help="该篇无未决后写回，否则不写")
    args = parser.parse_args(argv)
    if args.export and (args.apply or args.user or args.agent):
        parser.error("--export 不与回传或写回参数组合")
    chunk = chunk_root or config.chunk_root()
    corpus = chunk.parent / "corpus" if chunk_root else corpus_config.corpus_root()
    try:
        return _run(args, chunk, corpus)
    except (ValueError, OSError, KeyError, TypeError, AttributeError) as exc:
        print(f"裁决停止：{exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
