"""无 text_id：L0 书根 + L5/L6 疾病谱虚拟节点。指定 corpus 则该书/篇 document 根。"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from tools.wiki.disclose import disclose  # noqa: E402
from tools.wiki.store import WikiError  # noqa: E402


def catalog(repo: Path, *, corpus_id: str | None = None) -> list[dict]:
    # with_children 只给 catalog：书根带章列表；disclose 文本行不被 children 撑爆。
    return disclose(repo, level=0, corpus_id=corpus_id, with_children=True)


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(description="列出书根目录与摘要。")
    p.add_argument("--corpus", default=None)
    p.add_argument("--repo", type=Path, default=None, help=argparse.SUPPRESS)
    return p


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    repo = args.repo or ROOT
    try:
        rows = catalog(repo, corpus_id=args.corpus)
    except WikiError as exc:
        print(f"catalog 失败: {exc}", file=sys.stderr)
        return 1
    # CLI 只打 JSON，方便复制 unit_id。库函数仍返回 list[dict]，Agent 不走这里。
    print(json.dumps({"n": len(rows), "items": rows}, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
