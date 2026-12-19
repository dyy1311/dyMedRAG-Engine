#!/usr/bin/env python3
"""fetch_literature.py — 抓取疾病谱 OA 文献（Europe PMC，L5 文献层）

spec 0004 策略（tools/disease_matching 为唯一规则源）：
  - 各谱独立配额（上限）：20 篇/谱，hypertension/diabetes 30；
  - 分层召回：TITLE/KW → ABSTRACT → 全文（候选 >=50，h/d >=75）；
  - 本地六级精排：tier_match 分级 + 收录门槛（T1-T5，宁缺毋滥，不满额不凑数）；
  - L5 口径：PUB_TYPE=(Review OR RCT)；同级按 RCT+权威白名单 > 综述+白名单
    > RCT > 综述（l5_sort_key），再按引用数降序。

用法：
  python tools/corpus/fetch/fetch_literature.py [--years 5] [--out corpus/literature]

输出：
  corpus/literature/{disease}/PMC{id}.txt   # 头部含 # Hit: {tier}
  （manifest 由 tools/corpus/manifest/build_literature_manifest.py --relabel / --verify 统一维护）
"""
import argparse
import sys
import time
from datetime import datetime
from pathlib import Path

import requests

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT))

from tools.corpus import config as _cfg  # noqa: E402
from tools.corpus.clean.clean_corpus import clean_text  # noqa: E402
from tools.corpus.label.disease_matching import (  # noqa: E402
    DISEASE_QUOTA,
    l5_sort_key,
    load_disease_terms,
    select_candidates,
    spectra_from_cli,
    tier_match,
)
from tools.corpus.log import get_logger, setup_logging  # noqa: E402

log = get_logger(__name__)

API = "https://www.ebi.ac.uk/europepmc/webservices/rest"


# ---------- 检索式 ----------

def _l5_base(years: int) -> str:
    """L5 公共过滤：OA + MED + (Review OR RCT) + 近 N 年。"""
    end_year = datetime.now().year
    start_year = end_year - years
    return (
        f'OPEN_ACCESS:Y AND SRC:MED '
        f'AND (PUB_TYPE:"Review" OR PUB_TYPE:"Randomized Controlled Trial") '
        f'AND FIRST_PDATE:[{start_year}-01-01 TO {end_year}-12-31]'
    )


def _term_expr(term: str, level: int) -> str:
    """召回层级：1=TITLE/KW，2=ABSTRACT，3=全文。"""
    if level == 1:
        return f'(TITLE:"{term}" OR KW:"{term}")'
    if level == 2:
        return f'ABSTRACT:"{term}"'
    return f'"{term}"'


def build_tier_query(terms: list[str], level: int, base: str) -> str:
    term_q = " OR ".join(_term_expr(t, level) for t in terms)
    return f"({term_q}) AND {base}"


def search_all(query: str, n: int) -> list[dict]:
    """按引用数降序分页检索，最多返回 n 条。"""
    results = []
    cursor = "*"
    while len(results) < n:
        r = requests.get(
            f"{API}/search",
            params={"query": query, "format": "json", "pageSize": 50,
                    "resultType": "core", "cursorMark": cursor, "sort": "CITED desc"},
            timeout=30,
        )
        r.raise_for_status()
        d = r.json()
        batch = d.get("resultList", {}).get("result", [])
        if not batch:
            break
        results.extend(batch)
        cursor = d.get("nextCursorMark", "*")
        if cursor == "*":
            break
        time.sleep(0.5)
    return results[:n]


# 期刊黑名单（config 驱动，小写归一；空列表起步；命中即拒收）
_BL = _cfg.journal_blacklist()


def _is_blacklisted(res: dict, blacklist: set[str]) -> bool:
    """期刊命中黑名单判定：大小写归一 + 'The ' 前缀剥离变体双向匹配。"""
    ji = res.get("journalInfo") or {}
    title = (ji.get("journal") or {}).get("title", "")
    if not title:
        return False
    j = title.strip().lower()
    title_cands = {j, j[4:]} if j.startswith("the ") else {j}
    bl_cands = set(blacklist)
    for b in blacklist:
        if b.startswith("the "):
            bl_cands.add(b[4:])
    return bool(title_cands & bl_cands)


def recall(terms: list[str], n: int, base: str) -> list[dict]:
    """分层召回候选：TITLE/KW → ABSTRACT → 全文，按层填充到 n 条。

    期刊黑名单（corpus_config.yaml journals.blacklist）命中即拒收——
    与白名单加权语义严格分离（白名单管加权、黑名单管拒收）。
    """
    seen: set[str] = set()
    results: list[dict] = []
    for level in (1, 2, 3):
        if len(results) >= n:
            break
        log.info(f"    召回层 {level}（{'TITLE/KW' if level == 1 else 'ABSTRACT' if level == 2 else '全文'}）")
        for r in search_all(build_tier_query(terms, level, base), n):
            if _is_blacklisted(r, _BL):
                continue
            pmcid = r.get("pmcid")
            if not pmcid or pmcid in seen:
                continue
            seen.add(pmcid)
            results.append(r)
            if len(results) >= n:
                break
    return results


# ---------- 全文与解析 ----------

def fetch_fulltext_xml(pmcid: str) -> str | None:
    try:
        r = requests.get(f"{API}/{pmcid}/fullTextXML", timeout=30)
        if r.status_code == 200:
            return r.text
    except Exception:
        pass
    return None


def extract_text(xml: str) -> dict:
    """从 JATS XML 提取 title/abstract/body（body 保留 section 标题）。"""
    from lxml import etree
    try:
        root = etree.fromstring(xml.encode("utf-8"))
    except Exception:
        return {"title": "", "abstract": "", "body": ""}
    title = ""
    if root.findall(".//{*}article-title"):
        title = " ".join(root.findall(".//{*}article-title")[0].itertext()).strip()
    abstract = ""
    abs_el = root.find(".//{*}abstract")
    if abs_el is not None:
        abstract = " ".join(abs_el.itertext()).strip()
    body = ""
    body_el = root.find(".//{*}body")
    if body_el is not None:
        blocks = []
        for el in body_el.iter(etree.Element):
            if etree.QName(el).localname in ("title", "p"):
                t = " ".join(el.itertext()).strip()
                if t:
                    blocks.append(t)
        body = "\n\n".join(blocks)
    return {"title": clean_text(title), "abstract": clean_text(abstract), "body": clean_text(body)}


# ---------- 落盘 ----------

def _study_type(pub_types: list[str]) -> str:
    """研究类型标记（spec 0004 5.5 迭代裁决用）：RCT / Review / Other。"""
    types = [t.lower() for t in (pub_types or [])]
    if any("randomized controlled trial" in t for t in types):
        return "RCT"
    if any("review" in t for t in types):
        return "Review"
    return "Other"


def format_record(disease: str, res: dict, fields: dict, tier: int,
                  journal: str, dtype: str = "Other") -> str:
    pmcid = res.get("pmcid", "")
    pmid = res.get("pmid", "")
    year = res.get("pubYear", "")
    cited = res.get("citedByCount", 0)
    return "\n".join([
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
    ap = argparse.ArgumentParser(description="抓取疾病谱 OA 文献（L5）")
    ap.add_argument("--years", type=int, default=5)
    ap.add_argument("--out", type=Path, default=_cfg.path("l5_literature"))
    ap.add_argument("--disease", action="append", dest="diseases",
                    help="只抓指定谱，可重复；默认全谱")
    args = ap.parse_args()

    args.out.mkdir(parents=True, exist_ok=True)
    terms_map = load_disease_terms()
    base = _l5_base(args.years)
    total_added = 0
    order = spectra_from_cli(args.diseases)

    for disease in order:
        quota = DISEASE_QUOTA[disease]
        cand_n = 75 if quota >= 30 else 50
        log.info(f"[{disease}] 上限 {quota}，召回候选目标 {cand_n}")
        results = recall(terms_map[disease]["all_terms"], cand_n, base)

        scored: list[dict] = []
        for res in results:
            pmcid = res.get("pmcid")
            if not pmcid:
                continue
            if (args.out / disease / f"{pmcid}.txt").exists():
                continue  # 已存在不重抓
            xml = fetch_fulltext_xml(pmcid)
            if not xml:
                continue
            fields = extract_text(xml)
            if len(fields["body"]) < 200:
                continue  # 正文过短，跳过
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

        # 精排：tier → L5 四级（RCT+白名单/综述+白名单/RCT/综述）→ 引用降序
        scored.sort(
            key=lambda s: (
                *l5_sort_key(s["tier"], s["pub_types"], s["journal"]),
                -s["citations"],
            )
        )
        selected = select_candidates(scored, quota)

        ddir = args.out / disease
        ddir.mkdir(exist_ok=True)
        got = 0
        for s in selected:
            out_file = ddir / f"{s['pmcid']}.txt"
            if out_file.exists():
                continue
            out_file.write_text(
                format_record(disease, s["res"], s["fields"], s["tier"], s["journal"],
                              _study_type(s["pub_types"])),
                encoding="utf-8",
            )
            got += 1
        total_added += got
        log.info(f"  {disease}: 候选 {len(results)}，达标 {len(selected)}，"
              f"新增 {got}（上限 {quota}，宁缺毋滥）")

    # 抓取完成后按磁盘重建多标签 manifest（主标签 = 最高 tier）
    from tools.corpus.manifest.build_literature_manifest import rebuild

    rows = rebuild(args.out, "l5")
    log.info(f"[done] 本次新增 {total_added} 篇；manifest 重建 {len(rows)} 条"
        f"（唯一 PMCID）→ {args.out}")


if __name__ == "__main__":
    setup_logging()
    sys.exit(main())
