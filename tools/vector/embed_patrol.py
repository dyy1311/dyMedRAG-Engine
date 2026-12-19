#!/usr/bin/env python3
"""embed 巡检 CLI。逻辑在 patrol.py。"""
from __future__ import annotations

from tools.vector.patrol import main_embed


def main(argv: list[str] | None = None) -> int:
    return main_embed(argv)


if __name__ == "__main__":
    raise SystemExit(main())
