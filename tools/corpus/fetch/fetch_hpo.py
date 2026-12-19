#!/usr/bin/env python3
"""fetch_hpo.py — 下载 HPO 中文官方 babelon / synonyms 到 raw。

来源：https://github.com/obophenotype/hpo-translations （CC BY 4.0）
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT))

from tools.corpus import config as _cfg  # noqa: E402
from tools.corpus.fetch.fetch_http import download  # noqa: E402
from tools.corpus.log import get_logger, setup_logging  # noqa: E402

log = get_logger(__name__)

RAW_DIR = _cfg.path("l3_hpo_raw")
# GitHub Contents API 的 raw 媒体类型；同仓库官方文件，避开 raw.githubusercontent.com 被重置。
API = "https://api.github.com/repos/obophenotype/hpo-translations/contents/babelon"
ACCEPT = "application/vnd.github.raw+json"
FILES = (
    ("hp-zh.babelon.tsv", 100_000),
    ("hp-zh.synonyms.tsv", 1),  # 官方仓库目前是 72 字节 ROBOT 模板空壳
)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="下载 HPO 中文官方译文到 raw")
    g = ap.add_mutually_exclusive_group()
    g.add_argument("--dry-run", action="store_true", default=None)
    g.add_argument("--apply", action="store_true")
    g.add_argument("--verify", action="store_true")
    ap.add_argument("--force", action="store_true")
    args = ap.parse_args(argv)
    apply = bool(args.apply)
    verify = bool(args.verify)

    if verify:
        missing = [n for n, _m in FILES if not (RAW_DIR / n).is_file()]
        if missing:
            log.error(f"缺少 {missing}")
            return 1
        for name, min_b in FILES:
            p = RAW_DIR / name
            if p.stat().st_size < min_b:
                log.error(f"{p} 过小 {p.stat().st_size} < {min_b}")
                return 1
            log.info(f"[verify] {p} {p.stat().st_size} bytes")
        return 0

    for name, min_b in FILES:
        url = f"{API}/{name}"
        dest = RAW_DIR / name
        log.info(f"{url} → {dest}")
        if not apply:
            continue
        info = download(
            url, dest, expected="any", force=args.force, min_bytes=min_b,
            extra_headers={"Accept": ACCEPT}, timeout=120,
        )
        log.info(f"  size={info['size']} skipped={info.get('skipped')}")
    if not apply:
        log.info("dry-run，未下载")
    return 0


if __name__ == "__main__":
    setup_logging()
    sys.exit(main())
