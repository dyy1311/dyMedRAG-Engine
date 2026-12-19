#!/usr/bin/env python3
"""clean_l3_terms.py — Wikidata / HPO raw → ingest 中英 jsonl。

用法：
  mamba run -n agent python tools/corpus/clean/clean_l3_terms.py --source all
  mamba run -n agent python tools/corpus/clean/clean_l3_terms.py --source all --apply
  mamba run -n agent python tools/corpus/clean/clean_l3_terms.py --source all --verify
"""
from __future__ import annotations

import argparse
import hashlib
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT))

from tools.corpus import config as _cfg  # noqa: E402
from tools.corpus.clean.l3_terms import (  # noqa: E402
    dump_jsonl,
    load_hpo_raw,
    load_wikidata_raw,
    normalize_records,
)
from tools.corpus.log import get_logger, setup_logging  # noqa: E402

log = get_logger(__name__)

RAW_WD = _cfg.path("l3_wikidata_raw")
RAW_HPO = _cfg.path("l3_hpo_raw")
ING_WD = _cfg.path("l3_wikidata")
ING_HPO = _cfg.path("l3_hpo")


def _sha256(path: Path) -> str:
    h = hashlib.sha256()
    h.update(path.read_bytes())
    return h.hexdigest()


def _build(source: str) -> dict[str, list[dict]]:
    out: dict[str, list[dict]] = {}
    if source in ("wikidata", "all"):
        raw = RAW_WD / "wikidata_sparql.jsonl"
        if not raw.is_file():
            raise FileNotFoundError(f"缺少 Wikidata raw: {raw}")
        out["wikidata"] = normalize_records(load_wikidata_raw(raw), "wikidata")
    if source in ("hpo", "all"):
        if not RAW_HPO.is_dir():
            raise FileNotFoundError(f"缺少 HPO raw 目录: {RAW_HPO}")
        out["hpo"] = normalize_records(load_hpo_raw(RAW_HPO), "hpo")
    return out


def _targets() -> dict[str, Path]:
    return {
        "wikidata": ING_WD / "wikidata_terms.jsonl",
        "hpo": ING_HPO / "hpo_terms.jsonl",
    }


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="清洗 L3 Wikidata/HPO 中英对照")
    ap.add_argument("--source", choices=("wikidata", "hpo", "all"), default="all")
    g = ap.add_mutually_exclusive_group()
    g.add_argument("--dry-run", action="store_true", default=None)
    g.add_argument("--apply", action="store_true")
    g.add_argument("--verify", action="store_true")
    args = ap.parse_args(argv)
    apply = bool(args.apply)
    verify = bool(args.verify)
    try:
        built = _build(args.source)
    except FileNotFoundError as exc:
        log.error(str(exc))
        return 1
    targets = _targets()
    if verify:
        bad = 0
        for src, rows in built.items():
            path = targets[src]
            if not path.is_file():
                log.error(f"ingest 不存在: {path}")
                bad += 1
                continue
            disk = [json.loads(l) for l in path.read_text(encoding="utf-8").splitlines() if l.strip()]
            if [r["title_zh"] for r in disk] != [r["title_zh"] for r in rows] or len(disk) != len(rows):
                log.error(f"{src} 与 raw 重算不一致: disk={len(disk)} rebuild={len(rows)}")
                bad += 1
            else:
                log.info(f"[verify] {src} {len(rows)} 条 sha256={_sha256(path)}")
        return 1 if bad else 0
    for src, rows in built.items():
        path = targets[src]
        log.info(f"[{src}] {len(rows)} 条 → {path}")
        if apply:
            dump_jsonl(path, rows)
            log.info(f"  已写 {path} ({path.stat().st_size} bytes)")
        else:
            log.info("  dry-run，未写盘")
    return 0


if __name__ == "__main__":
    setup_logging()
    sys.exit(main())
