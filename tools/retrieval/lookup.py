#!/usr/bin/env python3
"""按 text_id 倒查切片原文与 ingest 行号。只读，不写四目录。"""
from __future__ import annotations

import argparse
import sqlite3
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from tools.retrieval.config import index_id as cfg_index_id, load_rag  # noqa: E402
from tools.retrieval.join import JoinError, fetch_texts  # noqa: E402
from tools.retrieval.scope import list_fts5_tables  # noqa: E402
from tools.vector.index_recipe import sparse_db_rel  # noqa: E402


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(description="text_id 倒查原文。可重复 --text-id。")
    p.add_argument("--text-id", action="append", dest="text_ids", required=True)
    p.add_argument("--repo", type=Path, default=None, help=argparse.SUPPRESS)
    return p


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    repo = args.repo or ROOT
    rag = load_rag(repo)
    db_path = repo / sparse_db_rel(cfg_index_id(rag))
    if not db_path.is_file():
        print(f"lookup 失败: 缺少 sparse.sqlite: {db_path}", file=sys.stderr)
        return 1
    conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
    try:
        rows = fetch_texts(
            list(args.text_ids),
            repo=repo,
            conn=conn,
            tables=list_fts5_tables(conn),
        )
    except JoinError as exc:
        print(f"lookup 失败: {exc}", file=sys.stderr)
        return 1
    finally:
        conn.close()
    for row in rows:
        print(f"text_id={row['text_id']}")
        print(f"corpus_id={row['corpus_id']}  unit_id={row['unit_id']}")
        print(f"collection={row['collection']}  layer={row['layer']}")
        print(f"work_title={row['work_title']}")
        print(f"source_path={row['source_path']}  lines={row['line_start']}-{row['line_end']}")
        print(f"chunk_title={row['chunk_title']}")
        print("-----")
        print(row["text"])
        print("")
    return 0


if __name__ == "__main__":
    sys.exit(main())
