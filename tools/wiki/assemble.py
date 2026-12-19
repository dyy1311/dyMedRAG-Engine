"""按 unit_id 组装正文。干默认不装全文。"""
from __future__ import annotations

import argparse
import logging
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from tools.vector.structure import retrieval_text  # noqa: E402
from tools.wiki.store import WikiError, WikiStore  # noqa: E402

log = logging.getLogger("tools.wiki.assemble")


def _ordered_texts(store: WikiStore, text_ids: list[str]) -> list[dict]:
    rows = [store.text(tid) for tid in text_ids]
    rows.sort(key=lambda r: int(r.get("chunk_index") or 0))
    out = []
    for row in rows:
        out.append(
            {
                "text_id": row["text_id"],
                "chunk_index": row.get("chunk_index"),
                "retrieval_text": retrieval_text(row),
            }
        )
    return out


def assemble(
    repo: Path,
    *,
    unit_id: str,
    assemble_text: bool = False,
) -> dict:
    """叶装 member 全量；干默认只摘要+子标题。"""
    store = WikiStore(repo)
    unit = store.unit(unit_id)
    children = [store.unit(cid) for cid in (unit.get("child_unit_ids") or [])]
    pack = {
        "unit_id": unit_id,
        "unit_level": unit.get("unit_level"),
        "unit_title": unit.get("unit_title") or "",
        "unit_abstract": unit.get("unit_abstract") or "",
        "child_titles": [str(c.get("unit_title") or "") for c in children],
        "texts": [],
    }
    is_leaf = not (unit.get("child_unit_ids") or [])
    if is_leaf:
        pack["texts"] = _ordered_texts(store, list(unit.get("member_text_ids") or []))
        return pack
    if assemble_text:
        log.warning("assemble-text：干/根 %s 装 member 全量，可能膨胀", unit_id)
        pack["texts"] = _ordered_texts(store, list(unit.get("member_text_ids") or []))
        return pack
    return pack


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(description="按 unit_id 组装正文。干默认不装全文。")
    p.add_argument("--unit-id", required=True, dest="unit_id")
    p.add_argument("--assemble-text", action="store_true")
    p.add_argument("--repo", type=Path, default=None, help=argparse.SUPPRESS)
    return p


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    repo = args.repo or ROOT
    try:
        pack = assemble(repo, unit_id=args.unit_id, assemble_text=args.assemble_text)
    except WikiError as exc:
        print(f"assemble 失败: {exc}", file=sys.stderr)
        return 1
    print(f"[assemble] unit_id={pack['unit_id']} level={pack['unit_level']}")
    print(f"  title={pack['unit_title']}")
    print(f"  abstract={pack['unit_abstract']}")
    if pack["child_titles"]:
        print("  children=" + " | ".join(pack["child_titles"]))
    for row in pack["texts"]:
        print(f"  text {row['text_id']}")
        print(row["retrieval_text"])
    return 0


if __name__ == "__main__":
    sys.exit(main())
