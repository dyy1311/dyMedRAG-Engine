#!/usr/bin/env python3
"""Qdrant 巡检 CLI。逻辑在 patrol.py。"""
from __future__ import annotations

from tools.vector.patrol import main_qdrant


def main(argv: list[str] | None = None) -> int:
    return main_qdrant(argv)


if __name__ == "__main__":
    raise SystemExit(main())
