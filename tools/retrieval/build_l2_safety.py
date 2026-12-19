#!/usr/bin/env python3
"""从 A5 投影 is_safety=true 到 sidecar。默认 dry-run；--apply 写盘。不改 A5。"""
from __future__ import annotations

import argparse
import sqlite3
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from tools.retrieval.l2 import A5_REL, L2Error, SIDECAR_REL, build_sidecar, iter_safety_sections  # noqa: E402


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        description="投影 A5 安全段到 l2_safety.sqlite。默认 dry-run；--apply 写 sidecar。"
    )
    mode = p.add_mutually_exclusive_group()
    mode.add_argument("--dry-run", action="store_true", help="只数 is_safety 行（默认）")
    mode.add_argument("--apply", action="store_true", help="写 vector/index/v1/l2_safety.sqlite")
    p.add_argument("--repo", type=Path, default=None, help=argparse.SUPPRESS)
    return p


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    repo = args.repo or ROOT
    a5 = repo / A5_REL
    dest = repo / SIDECAR_REL
    if not a5.is_file():
        print(f"build_l2_safety 失败: 缺少 A5 {a5}", file=sys.stderr)
        return 1
    try:
        if not args.apply:
            n = sum(1 for _ in iter_safety_sections(a5))
            print(f"[l2-safety] dry-run is_safety={n} dest={dest}")
            return 0
        dest.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(str(dest))
        try:
            n = build_sidecar(conn, iter_safety_sections(a5))
        finally:
            conn.close()
        print(f"[l2-safety] apply rows={n} dest={dest}")
        return 0
    except (L2Error, OSError, ValueError, sqlite3.Error) as exc:
        print(f"build_l2_safety 失败: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
