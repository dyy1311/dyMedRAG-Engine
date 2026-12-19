#!/usr/bin/env python3
"""disease_matching.py — 疾病词表与六级命中分级（spec 0004 唯一规则源）

职责：
  1. 疾病词表：10 谱（原 8 谱 + CAD/COPD；MeSH 规范名 + 同义词 + 并发症词），从
     corpus/terminology/mesh/mesh_terms.jsonl 动态加载同义词，可拓展；
  2. tier_match：六级命中分级 T1-T6（标题+关键词 > 关键词 > 标题 >
     摘要单疾病词>=5 > 正文单疾病词>10 > 摘要+正文合计>10），T0 无命中；
  3. primary_label：主标签 = tier 最小者；平局按命中总次数，再按谱顺序；
  4. 收录门槛（宁缺毋滥）：T1-T5 收录，T6/T0 拒收（MIN_INCLUSION_TIER=5）；
  5. l5_sort_key：L5 四级排序（RCT+白名单 > 综述+白名单 > RCT > 综述）；
     两级权威期刊白名单（Tier A IF>20 大刊 + Tier B 领域老牌专科刊）。

"""
from __future__ import annotations

import json
import re
import sys
from functools import lru_cache
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT))

from tools.corpus import config as _cfg  # noqa: E402

MESH_JSONL = _cfg.path("l3_mesh") / "mesh_terms.jsonl"

# ---------- 疾病谱静态定义（同义词/并发症词由 load_disease_terms 从 MeSH 补全） ----------

# key -> (MeSH 规范名, UI, 并发症词 [(name, ui), ...], 附加近义谱 [(name, ui), ...])
DISEASE_TERMS_DEF: dict[str, dict] = {
    "hypertension": {
        "canonical": "Hypertension", "mesh_ui": "D006973",
        "complications": [("Hypertensive Retinopathy", "D058437"),
                          ("Nephrosclerosis", "D009400")],
        "related": [],
        "extra": ["高血压", "高血压病"],
    },
    "diabetes": {
        "canonical": "Diabetes Mellitus", "mesh_ui": "D003920",
        "complications": [("Diabetic Nephropathies", "D003928"),
                          ("Diabetic Retinopathy", "D003930"),
                          ("Diabetic Neuropathies", "D003929"),
                          ("Diabetic Foot", "D017719")],
        "related": [],
        "extra": ["Diabetes", "糖尿病"],
    },
    "stroke": {
        "canonical": "Stroke", "mesh_ui": "D020521",
        "complications": [],
        "related": [("Cerebrovascular Disorders", "D002561")],
        "extra": ["脑卒中", "脑中风", "中风"],
    },
    "male_infertility": {
        "canonical": "Infertility, Male", "mesh_ui": "D007248",
        "complications": [], "related": [],
        "extra": ["男性不育", "男性不孕"],
    },
    "erectile_dysfunction": {
        "canonical": "Erectile Dysfunction", "mesh_ui": "D007172",
        "complications": [], "related": [],
        "extra": ["勃起功能障碍", "阳痿"],
    },
    "prostatic_hyperplasia": {
        "canonical": "Prostatic Hyperplasia", "mesh_ui": "D011470",
        "complications": [], "related": [],
        "extra": ["前列腺增生", "良性前列腺增生", "BPH"],
    },
    "premature_ejaculation": {
        "canonical": "Premature Ejaculation", "mesh_ui": "D061686",
        "complications": [], "related": [],
        # 文献收录中文名。查询口语别名不写这里，见 rag_config.route_disease_aliases。
        "extra": ["早泄"],
    },
    "varicocele": {
        "canonical": "Varicocele", "mesh_ui": "D014646",
        "complications": [], "related": [],
        "extra": ["精索静脉曲张"],
    },
    "coronary_artery_disease": {
        "canonical": "Coronary Artery Disease", "mesh_ui": "D003324",
        "complications": [("Myocardial Infarction", "D009203")],
        "related": [("Coronary Disease", "D003327"),
                    ("Myocardial Ischemia", "D017202")],
        "extra": ["CAD", "CHD", "coronary heart disease",
                  "ischemic heart disease", "冠心病",
                  "冠状动脉粥样硬化性心脏病"],
    },
    "copd": {
        "canonical": "Pulmonary Disease, Chronic Obstructive", "mesh_ui": "D029424",
        "complications": [],
        "related": [("Pulmonary Emphysema", "D004646")],
        "extra": ["COPD", "chronic obstructive pulmonary disease",
                  "chronic obstructive lung disease", "慢阻肺",
                  "慢性阻塞性肺病", "慢性阻塞性肺疾病"],
    },
}

# 谱顺序（主标签平局第二级依据）
DISEASE_ORDER: list[str] = list(DISEASE_TERMS_DEF.keys())


def spectra_from_cli(names: list[str] | None) -> list[str]:
    """CLI --disease 解析：空则全谱；未知名直接失败，不静默跳过。"""
    if not names:
        return list(DISEASE_ORDER)
    bad = [d for d in names if d not in DISEASE_TERMS_DEF]
    if bad:
        raise SystemExit(f"未知疾病谱 {bad}；合法值：{list(DISEASE_TERMS_DEF)}")
    return names

# 每谱配额上限（宁缺毋滥：上限而非任务量）
DISEASE_QUOTA: dict[str, int] = {
    "hypertension": 30, "diabetes": 30, "stroke": 20,
    "male_infertility": 20, "erectile_dysfunction": 20,
    "prostatic_hyperplasia": 20, "premature_ejaculation": 20, "varicocele": 20,
    "coronary_artery_disease": 20, "copd": 20,
}

# 收录门槛：T1-T5 收录，T6/T0 拒收（抓取收录线 = 存量删除线）
MIN_INCLUSION_TIER: int = 5

# ---------- 两级权威期刊白名单（spec 0004 第 5.4 节，用户可增删） ----------

AUTHORITATIVE_JOURNALS: dict[str, set[str]] = {
    "tier_a": {  # 综合大刊 IF>20
        "new england journal of medicine", "the lancet", "lancet",
        "lancet oncology", "lancet neurology",
        "lancet diabetes & endocrinology", "lancet global health",
        "jama", "bmj", "nature medicine",
        "nature reviews cardiology", "nature reviews endocrinology",
        "cell", "cell metabolism", "circulation", "european heart journal",
        "journal of the american college of cardiology", "jacc",
        "annals of internal medicine", "diabetes care",
        "journal of clinical investigation", "circulation research",
        "european urology",
    },
    "tier_b": {  # 领域老牌权威专科期刊（IF 不限，用户要求放行）
        "stroke", "hypertension", "journal of hypertension",
        "international journal of stroke", "cerebrovascular diseases",
        "diabetes", "diabetologia", "journal of urology",
        "bju international", "urology", "andrology",
        "asian journal of andrology", "journal of sexual medicine",
        "sexual medicine", "fertility and sterility", "human reproduction",
        "european respiratory journal", "thorax", "chest",
        "american journal of respiratory and critical care medicine",
        "international journal of copd",
    },
}


# ---------- MeSH 词表加载 ----------

def _load_mesh_records(mesh_path: Path) -> dict[str, dict]:
    """读 mesh_terms.jsonl -> {ui: record}（record 含 name/synonyms）。"""
    by_ui: dict[str, dict] = {}
    with mesh_path.open(encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            r = json.loads(line)
            by_ui[r["ui"]] = r
    return by_ui


@lru_cache(maxsize=1)
def load_disease_terms(mesh_path: str | None = None) -> dict[str, dict]:
    """加载疾病谱词表：canonical + 同义词 + 并发症词（含同义词）+ 近义谱。

    返回 key -> {"mesh_ui", "canonical", "synonyms": [...],
                 "complications": [{"name","ui","synonyms":[...]}],
                 "related": [{"name","ui","synonyms":[...]}],
                 "all_terms": [全部匹配词，去重]}
    """
    path = Path(mesh_path) if mesh_path else MESH_JSONL
    by_ui = _load_mesh_records(path)

    def _term_pack(name: str, ui: str) -> dict:
        rec = by_ui.get(ui, {"name": name, "synonyms": []})
        return {"name": rec["name"], "ui": ui, "synonyms": list(rec.get("synonyms", []))}

    out: dict[str, dict] = {}
    for key, d in DISEASE_TERMS_DEF.items():
        main = _term_pack(d["canonical"], d["mesh_ui"])
        complications = [_term_pack(n, u) for n, u in d["complications"]]
        related = [_term_pack(n, u) for n, u in d["related"]]

        all_terms: list[str] = [main["name"], *main["synonyms"]]
        for pack in (*complications, *related):
            all_terms.extend([pack["name"], *pack["synonyms"]])
        all_terms.extend(d.get("extra", []))
        # 去重（保序），空词剔除
        seen: set[str] = set()
        uniq = []
        for t in all_terms:
            t = t.strip()
            if t and t.lower() not in seen:
                seen.add(t.lower())
                uniq.append(t)

        out[key] = {
            "mesh_ui": d["mesh_ui"],
            "canonical": main["name"],
            "synonyms": list(main["synonyms"]),
            "complications": complications,
            "related": related,
            "all_terms": uniq,
        }
    return out


@lru_cache(maxsize=1)
def _terms_of(disease: str) -> tuple[str, ...]:
    """谱的全部匹配词（tuple，供正则缓存）。"""
    terms = load_disease_terms().get(disease, {}).get("all_terms", [])
    return tuple(terms)


@lru_cache(maxsize=4096)
def _pattern(word: str) -> re.Pattern:
    """词边界正则（大小写不敏感）。"""
    return re.compile(r"\b" + re.escape(word) + r"\b", re.IGNORECASE)


def _contains(text: str, word: str) -> bool:
    if not text or not word:
        return False
    return _pattern(word).search(text) is not None


def _count(text: str, word: str) -> int:
    if not text or not word:
        return 0
    return len(_pattern(word).findall(text))


# ---------- 六级命中分级 ----------

def tier_match(disease: str, title: str, keywords: list[str],
               abstract: str, body: str) -> int:
    """六级命中分级（spec 0004 第 3 节）。主词/并发症词任一命中取最高层。

    T1 标题 AND 关键词；T2 关键词；T3 标题；
    T4 摘要单疾病词 >=5；T5 正文单疾病词 >10；T6 摘要+正文合计 >10；T0 无命中。
    """
    terms = _terms_of(disease)
    if not terms:
        return 0

    kw_text = " ".join(keywords) if keywords else ""
    title_hit = any(_contains(title, w) for w in terms)
    kw_hit = any(_contains(kw_text, w) for w in terms)

    if title_hit and kw_hit:
        return 1
    if kw_hit:
        return 2
    if title_hit:
        return 3

    abs_counts = [_count(abstract, w) for w in terms]
    if any(c >= 5 for c in abs_counts):
        return 4
    body_counts = [_count(body, w) for w in terms]
    if any(c > 10 for c in body_counts):
        return 5
    if any(a + b > 10 for a, b in zip(abs_counts, body_counts)):
        return 6
    return 0


def _total_hits(disease: str, title: str, keywords: list[str],
                abstract: str, body: str) -> int:
    """谱内全部疾病词在四个字段的出现总次数（主标签平局第一级依据）。"""
    terms = _terms_of(disease)
    kw_text = " ".join(keywords) if keywords else ""
    return sum(
        _count(field, w)
        for w in terms
        for field in (title, kw_text, abstract, body)
    )


def primary_label(title: str, keywords: list[str], abstract: str,
                  body: str) -> tuple[str, dict[str, int]]:
    """主标签 = tier 最小者；平局按命中总次数；再平局按谱顺序。

    返回 (primary, tiers)：tiers 仅含命中达门槛（1<=tier<=5）的谱。
    """
    tiers: dict[str, int] = {}
    totals: dict[str, int] = {}
    for disease in DISEASE_ORDER:
        t = tier_match(disease, title, keywords, abstract, body)
        if 1 <= t <= MIN_INCLUSION_TIER:
            tiers[disease] = t
            totals[disease] = _total_hits(disease, title, keywords, abstract, body)
    if not tiers:
        return "", {}
    best = min(
        tiers,
        key=lambda d: (tiers[d], -totals[d], DISEASE_ORDER.index(d)),
    )
    return best, tiers


# ---------- 收录门槛与候选筛选 ----------

def is_included(tier: int) -> bool:
    """收录门槛：T1-T5 收录，T6/T0 拒收（宁缺毋滥）。"""
    return 1 <= tier <= MIN_INCLUSION_TIER


def select_candidates(scored: list[dict], quota: int) -> list[dict]:
    """门槛过滤 + 配额截断（不排序、不凑数）。

    输入应为已按排序键排好的候选序列；低于收录门槛者一律剔除，
    即使配额未满也不收录（宁缺毋滥）。
    """
    filtered = [c for c in scored if is_included(int(c.get("tier", 0)))]
    return filtered[:quota]


# ---------- 期刊白名单与 L5 排序 ----------

def is_authoritative_journal(journal: str) -> bool:
    """两级权威期刊白名单命中（normalize：小写 + 去 'the ' 前缀，完全匹配）。"""
    if not journal:
        return False
    j = journal.strip().lower()
    if j.startswith("the "):
        j = j[4:]
    return j in AUTHORITATIVE_JOURNALS["tier_a"] or j in AUTHORITATIVE_JOURNALS["tier_b"]


def l5_sort_key(tier: int, pub_types: list[str], journal: str) -> tuple:
    """L5 排序键：tier 优先；同级 RCT+白名单(0) > 综述+白名单(1) > RCT(2) > 综述(3)。"""
    is_rct = any("randomized controlled trial" in p.lower() for p in pub_types)
    is_wl = is_authoritative_journal(journal)
    order = (0 if is_rct else 1) + (0 if is_wl else 2)
    return (tier, order)


def journal_rank(journal: str) -> int:
    """期刊层级（IF 代理）：0=白名单 Tier A（IF>20 大刊），1=Tier B 领域刊，2=非白名单。"""
    if not journal:
        return 2
    j = journal.strip().lower()
    if j.startswith("the "):
        j = j[4:]
    if j in AUTHORITATIVE_JOURNALS["tier_a"]:
        return 0
    if j in AUTHORITATIVE_JOURNALS["tier_b"]:
        return 1
    return 2


def _parse_year(year) -> int:
    try:
        return int(str(year)[:4])
    except (ValueError, TypeError):
        return 0


def iterative_sort_key(tier: int, journal: str, year, pub_types, citations: int = 0) -> tuple:
    """迭代裁决序（spec 0004 5.5）：

    tier 升序 > 期刊层级（IF 代理）升序 > 年份新优先 > RCT(0) < 综述(1) < 普通(2)
    > 引用数降序兜底。pub_types 接受 "RCT"/"Review"/"Other" 字符串或
    Europe PMC pubTypeList 列表；年份缺失按 0（排最后）。
    """
    if isinstance(pub_types, str):
        types = [pub_types.lower()]
    elif pub_types:
        types = [str(t).lower() for t in pub_types]
    else:
        types = []
    if any("randomized controlled trial" in t or t == "rct" for t in types):
        study = 0
    elif any("review" in t for t in types):
        study = 1
    else:
        study = 2
    try:
        cites = int(citations)
    except (ValueError, TypeError):
        cites = 0
    return (int(tier), journal_rank(journal), -_parse_year(year), study, -cites)
