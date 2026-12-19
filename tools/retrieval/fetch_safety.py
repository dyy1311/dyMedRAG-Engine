#!/usr/bin/env python3
"""L2 六安全段直取。--set-id 或 --drug，不进 FTS5/Qdrant。"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from tools.retrieval.config import load_rag, safety_section_types, terms_paths  # noqa: E402
from tools.retrieval.l2 import (  # noqa: E402
    DrugCatalog,
    L2Error,
    SIDECAR_REL,
    fetch_safety,
    lookup_drug,
    resolve_drug,
)
from tools.retrieval.terms import load_glossaries  # noqa: E402


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(description="L2 六安全段直取。--set-id 与 --drug 互斥。")
    g = p.add_mutually_exclusive_group(required=True)
    g.add_argument("--set-id", dest="set_id", metavar="UUID", help="直接当版次主键")
    g.add_argument("--drug", metavar="NAME", help="中文先译成英文，再对 A4 entity_keys 精确匹配")
    p.add_argument("--repo", type=Path, default=None, help=argparse.SUPPRESS)
    return p


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    repo = args.repo or ROOT
    try:
        rag = load_rag(repo)
        if rag["collections"]["l2"]["status"] == "reserved":
            raise L2Error("未启用说明书层，未检索到安全段", exit_code=2)
        types = safety_section_types(rag)
        sidecar = repo / SIDECAR_REL
        drugs = DrugCatalog(repo)
        tables = load_glossaries(terms_paths(repo, rag))
        if args.drug:
            row = resolve_drug(args.drug, drugs, tables=tables)
            set_id = str(row["set_id"])
            drug_name = str(row.get("drug_name") or "")
        else:
            set_id = str(args.set_id)
            matched = lookup_drug(set_id, drugs)
            drug_name = str((matched or {}).get("drug_name") or "")
        sections = fetch_safety(set_id, sidecar, types)
    except L2Error as exc:
        print(f"fetch_safety 失败: {exc}", file=sys.stderr)
        query = (exc.payload or {}).get("query")
        aligned = (exc.payload or {}).get("aligned")
        if query and aligned and aligned != query:
            print(f"  query={query}  aligned={aligned}", file=sys.stderr)
        return exc.exit_code
    except (OSError, ValueError, KeyError) as exc:
        print(f"fetch_safety 失败: {exc}", file=sys.stderr)
        return 1
    print(f"set_id={set_id}  drug_name={drug_name}")
    width = max(len(k) for k in types)
    for key in types:
        rec = sections[key]
        print(f"  {key:<{width}}  {rec['status']:<8}  {rec['text']}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
