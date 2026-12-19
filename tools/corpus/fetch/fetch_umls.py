#!/usr/bin/env python3
"""fetch_umls.py — 抓取 UMLS 术语（中英映射，L3 术语层）

前置：需先在 https://uts.nlm.nih.gov/uts/ 注册 UTS 账号并申请 UMLS Metathesaurus
License，在 My Profile 获取 API Key，配置到环境变量。

用法：
  export UMLS_API_KEY=xxx
  python tools/corpus/fetch/fetch_umls.py --cui C0018802   # 查询单个概念的中英术语

说明：UMLS 中英术语映射的核心是 MRCONSO.RRF（概念表）。批量抓取有两种方式：
  1) REST API 逐 CUI 查询（慢，适合小规模）
  2) 下载 MRCONSO.RRF 全表（需 license，通过 UTS 下载页/FTP，约数 GB）

本脚本先实现 REST API 方式（验证认证可用）；全量 MRCONSO 下载需拿到 license 后
按 UTS 下载页指引走（认证后 wget --http-user --ask-password）。
"""
import argparse
import json
import os
import sys
from pathlib import Path

import requests

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT))

from tools.corpus import config as _cfg  # noqa: E402
from tools.corpus.log import get_logger, setup_logging  # noqa: E402
log = get_logger(__name__)


OUT_DIR = _cfg.path("l3_umls")
API = "https://uts-ws.nlm.nih.gov/rest"


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--cui", required=True, help="UMLS CUI（如 C0018802）")
    args = ap.parse_args()

    key = os.environ.get("UMLS_API_KEY")
    if not key:
        log.error("缺少 UMLS_API_KEY 环境变量")
        log.error("请先在 https://uts.nlm.nih.gov/uts/ 注册并获取 API Key")
        sys.exit(2)

    r = requests.get(
        f"{API}/content/current/CUI/{args.cui}/atoms",
        params={"apiKey": key},
        timeout=30,
    )
    r.raise_for_status()
    d = r.json()
    atoms = d.get("result", [])
    log.info(f"CUI={args.cui} 术语 atoms {len(atoms)} 条：")
    for a in atoms[:20]:
        log.info(f"  {a.get('language'):<4} {a.get('name')}  (term_type={a.get('termType')})")

    OUT_DIR.mkdir(parents=True, exist_ok=True)
    (OUT_DIR / "sample.json").write_text(json.dumps(d, ensure_ascii=False, indent=2), encoding="utf-8")
    log.info(f"[sample] 已存 {OUT_DIR/'sample.json'}（认证验证通过后，再规划全量 MRCONSO 下载）")


if __name__ == "__main__":
    setup_logging()
    sys.exit(main())
