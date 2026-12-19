#!/usr/bin/env python3
"""写 wiki 节点摘要。默认 dry-run；--apply 回写 unit 三字段。

--workers 对齐 build_embed：多篇文档级，单篇同层节点级，两层不叠。
每篇只写自己的 unit jsonl。
--apply 中途失败把已完成节点写到旁路 .wiki_ckpt，原 jsonl 不动；再跑续跑。
整本成功落盘后删除临时文件。
"""
from __future__ import annotations

import argparse
import sys
from functools import partial
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from tools.wiki.abstract import default_call_llm, run_jobs  # noqa: E402
from tools.wiki.inspect import format_inspect, inspect_units  # noqa: E402
from tools.wiki.store import WikiError, WikiStore, resolve_corpus_ids  # noqa: E402


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        description="按 plan_abstract 写 unit_abstract。默认 dry-run。"
    )
    scope = p.add_mutually_exclusive_group(required=True)
    scope.add_argument("--all", action="store_true")
    scope.add_argument("--group", metavar="GROUP")
    scope.add_argument("--corpus", metavar="ID")
    mode = p.add_mutually_exclusive_group()
    mode.add_argument("--dry-run", action="store_true")
    mode.add_argument(
        "--apply",
        action="store_true",
        help="回写 unit 三字段。中途失败保留旁路 .wiki_ckpt，再跑同一命令续跑；整本成功后删除临时文件",
    )
    p.add_argument(
        "--workers",
        type=int,
        default=1,
        help="并发线程数（默认 1=串行；多篇=文档级，单篇=同层节点级；两层不叠）",
    )
    p.add_argument(
        "--force",
        action="store_true",
        help="忽略已有摘要 content_hash，按当前提示词重写 generated 节点",
    )
    p.add_argument("--repo", type=Path, default=None, help=argparse.SUPPRESS)
    return p


def _counts(rows: list[dict]) -> tuple[int, int, int]:
    n_gen = sum(1 for r in rows if r.get("abstract_source") == "generated")
    n_ext = sum(1 for r in rows if r.get("abstract_source") == "extracted")
    n_none = sum(1 for r in rows if r.get("abstract_source") == "none")
    return n_gen, n_ext, n_none


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    repo = args.repo or ROOT
    apply = bool(args.apply)
    workers = max(1, args.workers)
    try:
        ids = resolve_corpus_ids(
            repo, all_docs=args.all, group=args.group, corpus=args.corpus
        )
    except WikiError as exc:
        print(f"[usage] {exc}", file=sys.stderr)
        return 2
    force = bool(args.force)
    print(f"[plan] docs={len(ids)} workers={workers} force={int(force)}", flush=True)

    def on_book(cid: str, rows: list[dict]) -> None:
        n_gen, n_ext, n_none = _counts(rows)
        tag = "wrote" if apply else "dry-run"
        print(
            f"  {tag:8} {cid}  units={len(rows)} "
            f"generated={n_gen} extracted={n_ext} none={n_none}",
            flush=True,
        )
        if not apply:
            return
        book_store = WikiStore(repo)
        book_store.ensure_corpus(cid)
        report = inspect_units(book_store, rows)
        print(format_inspect(cid, report), flush=True)
        if len(ids) == 1 or report["errors"] or report["warns"]:
            for sample in report["samples"]:
                print(
                    f"    sample lv{sample['unit_level']} "
                    f"{sample['unit_title']}: {sample['unit_abstract']}",
                    flush=True,
                )
        if report["errors"]:
            raise WikiError("inspect " + "; ".join(report["errors"][:5]))

    produced = run_jobs(
        repo,
        ids,
        apply=apply,
        call_llm=partial(default_call_llm, repo=repo) if apply else None,
        workers=workers,
        force=force,
        on_book=on_book,
    )
    ok = 0
    fail = 0
    for status, cid, rows, err in produced:
        if status == "fail":
            print(f"  fail     {cid}  {err}", file=sys.stderr)
            fail += 1
        else:
            ok += 1
    print(f"[{'apply' if apply else 'dry-run'}] ok={ok} fail={fail}", flush=True)
    return 1 if fail else 0


if __name__ == "__main__":
    sys.exit(main())
