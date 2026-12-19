#!/usr/bin/env python3
"""build_statpearls_index.py — StatPearls 三版溯源索引 + license 商用备案清单

为每个 bookid 生成 sidecar 索引行（不写回原文，CC BY-NC-ND 合规）：
  三版路径 + sha256 + size_bytes + clean_flags + license + 继承分类字段

输出：
  corpus/statpearls/statpearls_index.jsonl   # 每行一条溯源索引
  corpus/statpearls/license_manifest.json    # 按 license 分组的商用备案清单

用法：python tools/corpus/manifest/build_statpearls_index.py [--jobs 8]
"""
from __future__ import annotations

import argparse
import hashlib
import json
import re
import sys
from collections import Counter, defaultdict
from concurrent.futures import ProcessPoolExecutor
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT))

from tools.corpus import config as _cfg  # noqa: E402
from tools.corpus.field_contract import license_status_default  # noqa: E402
from tools.corpus.log import get_logger, setup_logging  # noqa: E402
log = get_logger(__name__)


RAW = _cfg.path("l4_statpearls_raw")
CLEAN = _cfg.path("l4_statpearls_clean")
INGEST = _cfg.path("l4_statpearls_ingest")
IDX = RAW / "_article_index.json"
META = RAW / "metadata.jsonl"
OUT_INDEX = RAW / "statpearls_index.jsonl"
OUT_LICENSE = RAW / "license_manifest.json"

LICENSE_HEAD = re.compile(r"# License:\s*([^|]+)")
LICENSE_CC_SHORT = re.compile(r"CC BY[-\w .]*\d\.\d")
LICENSE_CC_URL = re.compile(r"creativecommons\.org/licenses/([a-z\-]+)/(\d+(?:\.\d+)?)")

# 禁商用的 license（NC 条款），商用版须整体排除
NONCOMMERCIAL = {"CC BY-NC-ND 4.0", "CC BY-NC-SA 4.0", "CC BY-NC 4.0"}


def sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def _cc_from_code(code: str, version: str) -> str:
    """licenses/by-nc-nd → CC BY-NC-ND 4.0"""
    parts = code.split("-")
    name = "CC BY" + "".join("-" + p.upper() for p in parts[1:])
    return f"{name} {version}"


def extract_license(text: str) -> str:
    """真实 license：正文 Copyright 声明优先（短名 > URL 代码 > 长名），回退头行。

    fetch_statpearls.mjs 统一写的头部 # License 可能不准确（如 NBK430850 头写
    CC BY-NC-ND 4.0，但正文 Copyright 实为 CC BY 4.0），故以正文为准。
    """
    for line in text.splitlines():
        if "Creative Commons" in line or line.startswith("Copyright"):
            m = LICENSE_CC_SHORT.search(line)
            if m:
                return m.group(0).strip()
            m = LICENSE_CC_URL.search(line)
            if m:
                return _cc_from_code(m.group(1), m.group(2))
    m2 = LICENSE_HEAD.search(text)
    return m2.group(1).strip() if m2 else "unknown"


def _row_task(args: tuple[Any, ...]) -> dict[str, Any]:
    bookid, title, pmid, year, meta = args
    raw = RAW / f"{bookid}.txt"
    clean = CLEAN / f"{bookid}.txt"
    ingest = INGEST / f"{bookid}.txt"

    dirs = {"raw": _cfg.rel("l4_statpearls_raw"),
            "clean": _cfg.rel("l4_statpearls_clean"),
            "ingest": _cfg.rel("l4_statpearls_ingest")}
    versions = {}
    for key, p in (("raw", raw), ("clean", clean), ("ingest", ingest)):
        if p.exists():
            versions[key] = {
                "path": f"{dirs[key]}/{p.name}",
                "sha256": sha256(p),
                "size_bytes": p.stat().st_size,
            }

    license_ = extract_license(ingest.read_text(encoding="utf-8", errors="replace"))

    return {
        "bookid": bookid,
        "title": title,
        "pmid": pmid,
        "year": year,
        "status": meta.get("status", "unknown"),
        "audience": meta.get("audience", "unknown"),
        "layer": "L4",
        "source_type": "clinical_reference",
        "license": license_,
        "license_status": license_status_default(license_),
        "subject": "clinical_reference",
        "mesh": meta.get("mesh", []),
        "categories": meta.get("categories", []),
        "versions": versions,
        "clean_flags": {
            "drop_figures": True,
            "drop_references": True,
            "clean_inline_citations": True,
        },
    }


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--jobs", type=int, default=8)
    a = ap.parse_args()

    articles = json.loads(IDX.read_text(encoding="utf-8"))
    meta_by_id = {
        json.loads(l)["bookid"]: json.loads(l)
        for l in META.read_text(encoding="utf-8").splitlines()
        if l.strip()
    }

    tasks = [
        (e.get("bookid"), e.get("title", ""), e.get("pmid", ""), e.get("year", ""),
         meta_by_id.get(e.get("bookid"), {}))
        for e in articles
        if e.get("bookid")
    ]

    rows: list[dict[str, Any]] = []
    with ProcessPoolExecutor(max_workers=a.jobs) as ex:
        rows = list(ex.map(_row_task, tasks, chunksize=64))

    rows.sort(key=lambda r: r["bookid"])
    OUT_INDEX.write_text(
        "\n".join(json.dumps(r, ensure_ascii=False) for r in rows) + "\n",
        encoding="utf-8",
    )
    log.info(f"[index] 溯源索引写入 {OUT_INDEX}（{len(rows)} 行）")

    # license 分组 + 商用备案清单
    dist = Counter(r["license"] for r in rows)
    by_license = defaultdict(list)
    for r in rows:
        by_license[r["license"]].append(r["bookid"])

    manifest = {
        "generated_at": datetime.now(timezone(timedelta(hours=8))).isoformat(),
        "total": len(rows),
        "license_distribution": dict(sorted(dist.items())),
        "commercial_eligible": [
            {"license": lic, "count": len(bids), "bookids": bids}
            for lic, bids in sorted(by_license.items())
            if lic not in NONCOMMERCIAL
        ],
        "commercial_excluded": [
            {"license": lic, "count": len(bids), "bookids": bids}
            for lic, bids in sorted(by_license.items())
            if lic in NONCOMMERCIAL
        ],
        "note": (
            "商用版 = commercial_eligible 语料；StatPearls 主体为 CC BY-NC-ND（禁商用），"
            "商用版须整体排除 commercial_excluded 中的 bookid。"
        ),
    }
    OUT_LICENSE.write_text(
        json.dumps(manifest, ensure_ascii=False, indent=1), encoding="utf-8"
    )
    log.info(f"[license] 商用备案清单写入 {OUT_LICENSE}")
    for lic, n in dist.items():
        tag = "禁商用" if lic in NONCOMMERCIAL else "可商用"
        log.info(f"  {lic}: {n} 篇（{tag}）")


if __name__ == "__main__":
    setup_logging()
    sys.exit(main())
