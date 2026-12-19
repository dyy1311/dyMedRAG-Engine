#!/usr/bin/env python3
"""fetch_literature_l6.py — 抓取疾病谱最新前沿文献（Europe PMC，L6 前沿层）

L6 层定位：最新原始文献（近 1-2 年），最前沿但**未经时间检验**。
仅作「新视角启发」，绝不作诊断/结论依据；检索低权重 + 强标注「前沿未验证」。

spec 0004 策略（与 L5 共用 tools/disease_matching 规则源）：
  - 8 谱独立配额（上限）：20 篇/谱，hypertension/diabetes 30；
  - 分层召回：TITLE/KW → ABSTRACT → 全文（候选 >=50，h/d >=75）；
  - 本地六级精排：tier_match + 收录门槛（T1-T5，宁缺毋滥）；
  - L6 排序：tier 优先，同级引用数降序（不限 PUB_TYPE）。

用法：
  首次全量：python tools/corpus/fetch/fetch_literature_l6.py --years 2
  每周增量：python tools/corpus/fetch/fetch_literature_l6.py --incremental

输出：
  corpus/literature_l6/{disease}/PMC{id}.txt   # 头部强标注 Layer + # Hit: {tier}
  corpus/literature_l6/.last_update            # 增量时间戳（state）
"""
import argparse
import sys
import time
from datetime import datetime, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT))

from tools.corpus import config as _cfg  # noqa: E402
from tools.corpus.label.disease_matching import (  # noqa: E402
    DISEASE_QUOTA,
    load_disease_terms,
    select_candidates,
    spectra_from_cli,
    tier_match,
)
from tools.corpus.fetch.fetch_literature import (  # noqa: E402
    _study_type,
    extract_text,
    fetch_fulltext_xml,
    recall,
)
from tools.corpus.log import get_logger, setup_logging  # noqa: E402

log = get_logger(__name__)

L6_TAG = "# Layer: L6 前沿（未经验证，仅作新视角启发，不作诊断/结论依据）"


def _l6_base(start_date: str, end_date: str) -> str:
    """L6 公共过滤：OA + MED + 时间窗（不限 PUB_TYPE）。"""
    return f'OPEN_ACCESS:Y AND SRC:MED AND FIRST_PDATE:[{start_date} TO {end_date}]'


def format_record_l6(disease: str, res: dict, fields: dict, tier: int,
                     journal: str, dtype: str = "Other") -> str:
    pmcid = res.get("pmcid", "")
    pmid = res.get("pmid", "")
    year = res.get("pubYear", "")
    cited = res.get("citedByCount", 0)
    return "\n".join([
        L6_TAG,
        f"# {fields['title'] or res.get('title', '')}",
        f"# Disease: {disease} | PMCID: {pmcid} | PMID: {pmid}",
        f"# Year: {year} | Citations: {cited} | Journal: {journal}",
        f"# Hit: {tier}",
        f"# Type: {dtype}",
        f"# Source: Europe PMC OA | License: see PMC article",
        "",
        "## 摘要",
        "",
        fields["abstract"],
        "",
        "## 正文",
        "",
        fields["body"],
    ])


def main() -> None:
    ap = argparse.ArgumentParser(description="抓取疾病谱最新前沿文献（L6）")
    ap.add_argument("--years", type=int, default=2)
    ap.add_argument("--incremental", action="store_true", help="只抓最近 7 天新增")
    ap.add_argument("--out", type=Path, default=_cfg.path("l6_literature"))
    ap.add_argument("--disease", action="append", dest="diseases",
                    help="只抓指定谱，可重复；默认全谱")
    args = ap.parse_args()

    args.out.mkdir(parents=True, exist_ok=True)
    state_file = args.out / ".last_update"

    today = datetime.now()
    if args.incremental:
        start = (today - timedelta(days=7)).strftime("%Y-%m-%d")
        end = today.strftime("%Y-%m-%d")
    else:
        start = (today - timedelta(days=365 * args.years)).strftime("%Y-%m-%d")
        end = today.strftime("%Y-%m-%d")
    log.info(f"[l6] 时间窗 {start} ~ {end}")

    terms_map = load_disease_terms()
    base = _l6_base(start, end)
    total_added = 0
    order = spectra_from_cli(args.diseases)

    for disease in order:
        quota = DISEASE_QUOTA[disease]
        cand_n = 75 if quota >= 30 else 50
        log.info(f"[l6] {disease} 上限 {quota}，召回候选目标 {cand_n}")
        results = recall(terms_map[disease]["all_terms"], cand_n, base)

        scored: list[dict] = []
        for res in results:
            pmcid = res.get("pmcid")
            if not pmcid:
                continue
            if (args.out / disease / f"{pmcid}.txt").exists():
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
            pub_types = res.get("pubTypeList") or []
            tier = tier_match(
                disease,
                fields["title"] or res.get("title", ""),
                keywords, fields["abstract"], fields["body"],
            )
            scored.append({
                "res": res, "fields": fields, "pmcid": pmcid, "tier": tier,
                "journal": journal, "pub_types": pub_types,
                "citations": res.get("citedByCount", 0),
            })

        # L6 精排：tier 优先，同级引用降序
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
                format_record_l6(disease, s["res"], s["fields"], s["tier"], s["journal"],
                                 _study_type(s["pub_types"])),
                encoding="utf-8",
            )
            got += 1
        total_added += got
        log.info(f"  {disease}: 候选 {len(results)}，达标 {len(selected)}，"
              f"新增 {got}（上限 {quota}，宁缺毋滥）")

    state_file.write_text(today.strftime("%Y-%m-%d"), encoding="utf-8")
    # 抓取完成后按磁盘重建多标签 manifest（主标签 = 最高 tier）
    from tools.corpus.manifest.build_literature_manifest import rebuild

    rows = rebuild(args.out, "l6")
    log.info(f"[done] 本次新增 {total_added} 篇；manifest 重建 {len(rows)} 条"
        f"（唯一 PMCID）→ {args.out}")


if __name__ == "__main__":
    setup_logging()
    sys.exit(main())
