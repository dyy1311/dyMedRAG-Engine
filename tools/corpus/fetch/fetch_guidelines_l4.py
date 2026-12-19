#!/usr/bin/env python3
"""fetch_guidelines_l4.py — 抓 OA 临床指南（Europe PMC，L4）

复用 fetch_literature 的召回、全文 XML 与抽取，不另起 HTTP 内核。
口径：OPEN_ACCESS + Practice Guideline/Guideline；六级命中与宁缺毋滥仍走
disease_matching。默认只抓 CLI 指定谱。

用法：
  python -m tools.corpus.fetch.fetch_guidelines_l4 \\
      --disease coronary_artery_disease --disease copd

输出：
  corpus/ingest/l4_guidelines/{disease}/PMC{id}.txt
  真章是 H1 标题；元数据是 HTML 注释，不进 wiki heading。
"""
from __future__ import annotations

import argparse
import sys
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT))

from tools.corpus import config as _cfg  # noqa: E402
from tools.corpus.fetch.fetch_literature import (  # noqa: E402
    extract_text,
    fetch_fulltext_xml,
    recall,
)
from tools.corpus.label.disease_matching import (  # noqa: E402
    load_disease_terms,
    select_candidates,
    spectra_from_cli,
    tier_match,
)
from tools.corpus.log import get_logger, setup_logging  # noqa: E402

log = get_logger(__name__)

# 指南篇数远少于文献；配额是上限，不满不凑。
L4_GUIDELINE_QUOTA = 8


def _l4_base(years: int) -> str:
    """L4 指南过滤：OA + MED + 指南类型 + 近 N 年。"""
    end_year = datetime.now().year
    start_year = end_year - years
    return (
        'OPEN_ACCESS:Y AND SRC:MED '
        'AND (PUB_TYPE:"Practice Guideline" OR PUB_TYPE:"Guideline") '
        f'AND FIRST_PDATE:[{start_year}-01-01 TO {end_year}-12-31]'
    )


def format_guideline(disease: str, res: dict, fields: dict, tier: int,
                     journal: str) -> str:
    """L4 ingest：元数据注释 + H1 真章 + 摘要/正文两节。"""
    pmcid = res.get("pmcid", "")
    pmid = res.get("pmid", "")
    year = res.get("pubYear", "")
    cited = res.get("citedByCount", 0)
    title = fields["title"] or res.get("title", "") or pmcid
    return "\n".join([
        "<!-- Layer: L4 临床知识层 -->",
        "<!-- Source_Type: guideline -->",
        "<!-- License: CC BY (PMC OA) -->",
        f"<!-- Year: {year} -->",
        f"<!-- Disease: {disease} | PMCID: {pmcid} | PMID: {pmid} -->",
        f"<!-- Journal: {journal} | Citations: {cited} | Hit: {tier} -->",
        f"<!-- Source: Europe PMC OA -->",
        "",
        f"# {title}",
        "",
        "## 摘要",
        "",
        fields["abstract"],
        "",
        "## 正文",
        "",
        fields["body"],
        "",
    ])


def main() -> int:
    ap = argparse.ArgumentParser(description="抓 OA 临床指南进 L4")
    ap.add_argument("--years", type=int, default=10)
    ap.add_argument("--out", type=Path, default=_cfg.path("l4_guidelines_ingest"))
    ap.add_argument("--disease", action="append", dest="diseases", required=True,
                    help="疾病谱，可重复。L4 扩谱必须显式指定，避免误抓全谱")
    args = ap.parse_args()

    order = spectra_from_cli(args.diseases)
    args.out.mkdir(parents=True, exist_ok=True)
    terms_map = load_disease_terms()
    base = _l4_base(args.years)
    total_added = 0

    for disease in order:
        quota = L4_GUIDELINE_QUOTA
        cand_n = 50
        log.info(f"[l4-gdl] {disease} 上限 {quota}，召回候选目标 {cand_n}")
        results = recall(terms_map[disease]["all_terms"], cand_n, base)

        scored: list[dict] = []
        for res in results:
            pmcid = res.get("pmcid")
            if not pmcid:
                continue
            out_file = args.out / disease / f"{pmcid}.txt"
            if out_file.exists():
                continue
            xml = fetch_fulltext_xml(pmcid)
            if not xml:
                continue
            fields = extract_text(xml)
            if len(fields["body"]) < 200:
                continue
            keywords = res.get("keywordList") or []
            ji = res.get("journalInfo") or {}
            journal = (ji.get("journal") or {}).get("title", "")
            tier = tier_match(
                disease,
                fields["title"] or res.get("title", ""),
                keywords, fields["abstract"], fields["body"],
            )
            scored.append({
                "res": res, "fields": fields, "pmcid": pmcid, "tier": tier,
                "journal": journal,
                "citations": res.get("citedByCount", 0),
            })

        scored.sort(key=lambda s: (s["tier"], -s["citations"]))
        selected = select_candidates(scored, quota)

        ddir = args.out / disease
        ddir.mkdir(exist_ok=True)
        got = 0
        for s in selected:
            out_file = ddir / f"{s['pmcid']}.txt"
            if out_file.exists():
                continue
            out_file.write_text(
                format_guideline(disease, s["res"], s["fields"], s["tier"],
                                 s["journal"]),
                encoding="utf-8",
            )
            got += 1
        total_added += got
        log.info(f"  {disease}: 候选 {len(results)}，达标 {len(selected)}，"
                 f"新增 {got}（上限 {quota}，宁缺毋滥）")

    log.info(f"[done] L4 指南本次新增 {total_added} 篇 → {args.out}")
    return 0


if __name__ == "__main__":
    setup_logging()
    sys.exit(main())
