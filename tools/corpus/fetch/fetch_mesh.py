#!/usr/bin/env python3
"""fetch_mesh.py — 下载并解析 MeSH 主题词 XML（L3 术语层）

从 NLM 公开源下载 desc{year}.xml（无需注册），流式解析 DescriptorRecord，
提取 主题词 / 树编号 / 同义词，输出 JSONL。

用法：
  python tools/corpus/fetch/fetch_mesh.py [--year 2026]

输出：
  corpus/terminology/mesh/mesh_terms.jsonl    # 每行一个 DescriptorRecord
  corpus/terminology/mesh/desc{year}.xml      # 原始 XML（保留供复核）

字段（每行 JSON）：
  ui            DescriptorUI（D 开头，唯一主键）
  name          DescriptorName/String（首选主题词）
  tree_numbers  TreeNumberList（树层级，如 D03.633.100.221.173）
  synonyms      Concept/Term 同义词（去重、排除首选名）

依赖：requests + lxml（已在 mamba agent 环境）。
"""
import argparse
import json
import sys
from pathlib import Path

import requests
from lxml import etree

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT))

from tools.corpus import config as _cfg  # noqa: E402
from tools.corpus.log import get_logger, setup_logging  # noqa: E402
log = get_logger(__name__)


OUT_DIR = _cfg.path("l3_mesh")
BASE_URL = "https://nlmpubs.nlm.nih.gov/projects/mesh/MESH_FILES/xmlmesh/desc{year}.xml"
UA = {"User-Agent": "Mozilla/5.0"}


def download(url: str, dest: Path) -> None:
    log.info(f"[download] {url}")
    with requests.get(url, headers=UA, stream=True, timeout=120) as r:
        r.raise_for_status()
        total = int(r.headers.get("Content-Length", 0))
        done = 0
        with dest.open("wb") as f:
            for chunk in r.iter_content(chunk_size=1024 * 1024):
                f.write(chunk)
                done += len(chunk)
                if total:
                    log.info(f"  {done / total * 100:5.1f}%  ({done // (1024*1024)} MB / "
                          f"{total // (1024*1024)} MB)")
    log.info(f"[download] 完成 → {dest} ({dest.stat().st_size} bytes)")


def parse(xml_path: Path, out_path: Path) -> int:
    log.info(f"[parse] {xml_path} → {out_path}")
    seen = 0
    with out_path.open("w", encoding="utf-8") as out:
        for event, elem in etree.iterparse(str(xml_path), tag="DescriptorRecord",
                                           events=("end",)):
            ui = (elem.findtext("DescriptorUI") or "").strip()
            name = (elem.findtext("DescriptorName/String") or "").strip()
            tree = [t.text.strip() for t in elem.findall("TreeNumberList/TreeNumber") if t.text]
            synonyms = set()
            for cn in elem.findall("ConceptList/Concept/ConceptName/String"):
                if cn.text and cn.text.strip():
                    synonyms.add(cn.text.strip())
            for tm in elem.findall("ConceptList/Concept/TermList/Term/String"):
                if tm.text and tm.text.strip():
                    synonyms.add(tm.text.strip())
            synonyms.discard(name)
            out.write(json.dumps({
                "ui": ui,
                "name": name,
                "tree_numbers": tree,
                "synonyms": sorted(synonyms),
            }, ensure_ascii=False) + "\n")
            seen += 1
            if seen % 5000 == 0:
                log.info(f"  ... {seen} 条")
            # 释放内存：clear 当前元素并删除已处理的兄弟节点
            elem.clear()
            while elem.getprevious() is not None:
                del elem.getparent()[0]
    log.info(f"[parse] 完成，共 {seen} 条 → {out_path}")
    return seen


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--year", default="2026")
    args = ap.parse_args()

    OUT_DIR.mkdir(parents=True, exist_ok=True)
    xml_path = OUT_DIR / f"desc{args.year}.xml"
    out_path = OUT_DIR / "mesh_terms.jsonl"

    if not xml_path.exists():
        download(BASE_URL.format(year=args.year), xml_path)
    else:
        log.warning(f"[skip] 已存在 {xml_path}（{xml_path.stat().st_size} bytes），跳过下载")

    if out_path.exists():
        log.warning(f"[skip] 已存在 {out_path}，跳过解析（如需重跑请先删除）")
        count = sum(1 for _ in out_path.open(encoding="utf-8"))
    else:
        count = parse(xml_path, out_path)

    log.info(f"[done] MeSH 术语 {count} 条 → {out_path}")


if __name__ == "__main__":
    setup_logging()
    sys.exit(main())
