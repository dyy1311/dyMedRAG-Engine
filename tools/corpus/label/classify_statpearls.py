#!/usr/bin/env python3
"""classify_statpearls.py — StatPearls 语料分类标注（状态/受众/MeSH）

不修改任何 .txt 原文（CC BY-NC-ND 4.0 的 ND 条款禁止改编原文），
只生成独立的 sidecar 元数据文件，用 bookid 关联原文：

  corpus/statpearls/metadata.jsonl            # 每行一条完整元数据
  corpus/statpearls/archived_manifest.json    # Archived 独立清单
  corpus/statpearls/nursing_manifest.json     # 护理向独立清单

分类字段（每行 JSON）：
  bookid / title / pmid / year       # 继承自 _article_index.json
  status          active | archived  # 是否 (Archived)
  audience        physician | nursing| 医师版 / 护理版
  mesh            [{ui,name,tree,cats}]  # 匹配到的 MeSH 主题词
  categories      顶层 MeSH 树学科大类（中文）

用法：
  python3 tools/corpus/label/classify_statpearls.py [--dry-run] [--sample N]
"""
import argparse
import collections
import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT))

from tools.corpus import config as _cfg  # noqa: E402
from tools.corpus.log import get_logger, setup_logging  # noqa: E402
log = get_logger(__name__)


_SP_RAW = _cfg.path("l4_statpearls_raw")
IDX = _SP_RAW / "_article_index.json"
MESH = _cfg.path("l3_mesh") / "mesh_terms.jsonl"
OUT_META = _SP_RAW / "metadata.jsonl"
OUT_ARCH = _SP_RAW / "archived_manifest.json"
OUT_NURS = _SP_RAW / "nursing_manifest.json"

# MeSH 树编号顶层字母 -> 学科大类（MeSH 官方英文一级分类名；2026-10-23 英文化，
# 对齐「字段元素无特殊情况一律英文」规则；侧车分类标签仅人读/路由候选，
# 中英文术语对应由 L3 术语层（ICD-11/UMLS）承担，不依赖本字段）
CAT_EN = {
    "A": "Anatomy", "B": "Organisms", "C": "Diseases", "D": "Chemicals and Drugs",
    "E": "Analytical, Diagnostic and Therapeutic Techniques, and Equipment",
    "F": "Psychiatry and Psychology", "G": "Phenomena and Processes",
    "H": "Disciplines and Occupations",
    "I": "Anthropology, Education, Sociology, and Social Phenomena",
    "J": "Technology, Industry, and Agriculture", "K": "Humanities",
    "L": "Information Science", "M": "Named Groups", "N": "Health Care",
    "V": "Publication Characteristics", "Z": "Geographicals",
}


def norm(s: str) -> str:
    """规范化：小写 + 去标点（保留字母数字空格）+ 合并空格。"""
    s = re.sub(r"[^a-z0-9 ]", " ", s.lower())
    return re.sub(r"\s+", " ", s).strip()


def strip_markers(title: str) -> str:
    """剥离尾部标记后缀 (Archived) / (Nursing) 等，返回干净标题。"""
    t = re.sub(r"\s*\((?:Archived|Nursing)\)", "", title, flags=re.I)
    return t.strip()


def build_mesh_index():
    """加载 MeSH，构建 规范化键->term 映射 + token 倒排索引。

    返回 (exact, token_index)：
      exact        norm(name|synonym|倒装名) -> [term]
      token_index  token -> set(规范化键)
    """
    exact = {}          # norm -> [term]
    token_index = collections.defaultdict(set)
    for line in Path(MESH).read_text(encoding="utf-8").splitlines():
        r = json.loads(line)
        name = r["name"]
        keys = {norm(name)}
        # 倒装：'Conjunctivitis, Bacterial' -> 'bacterial conjunctivitis'
        if "," in name:
            parts = [p.strip() for p in name.split(",")]
            if len(parts) == 2:
                keys.add(norm(parts[1] + " " + parts[0]))
        for syn in r.get("synonyms", []):
            keys.add(norm(syn))
        for k in keys:
            if not k:
                continue
            exact.setdefault(k, []).append(r)
            for tok in k.split():
                token_index[tok].add(k)
    return exact, token_index


def match_mesh(title_clean: str, exact: dict, token_index: dict, max_hits: int = 6):
    """对干净标题做 MeSH 匹配（词边界安全）。

    优先级：精确整串 > MeSH-token 是标题 token 子集 > token 集合相等。
    返回命中 term 列表（去重，长名优先更特异）。
    """
    nt = norm(title_clean)
    nt_tokens = set(nt.split())
    hits = {}
    # 1) 精确匹配（含倒装）
    if nt in exact:
        for r in exact[nt]:
            hits[r["ui"]] = r
    # 2) token 子集匹配：MeSH 的每个词都出现在标题里（词边界安全，避免 'Palsy'->'Cerebral Palsy'）
    if not hits and nt_tokens:
        cand = set()
        for tok in nt_tokens:
            cand |= token_index.get(tok, set())
        for k in cand:
            kt = set(k.split())
            if kt and kt <= nt_tokens and len(k) >= 4:
                for r in exact[k]:
                    hits.setdefault(r["ui"], r)
                if len(hits) >= 20:
                    break
    # 3) token 集合完全相等（忽略顺序）
    if not hits and nt_tokens:
        cand = set()
        for tok in nt_tokens:
            cand |= token_index.get(tok, set())
        for k in cand:
            if set(k.split()) == nt_tokens:
                for r in exact[k]:
                    hits.setdefault(r["ui"], r)
    out = list(hits.values())
    out.sort(key=lambda r: -len(r["name"]))
    return out[:max_hits]


def detect_status_audience(title: str):
    """返回 (status, audience)。"""
    status = "archived" if re.search(r"\(Archived\)", title, flags=re.I) else "active"
    t = title.strip()
    # 护理向：带 (Nursing) 后缀（平行护理版），或含独立词 Nursing（护理主题系列）；
    # 排除 "Nursing Home"（养老院，属疾病主题而非护理版）。
    is_nursing = bool(re.search(r"\(Nursing\)", t, flags=re.I)) or (
        re.search(r"\bNursing\b", t, flags=re.I) and not re.search(r"Nursing Home", t, flags=re.I)
    )
    audience = "nursing" if is_nursing else "physician"
    return status, audience


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--dry-run", action="store_true", help="只统计，不写文件")
    ap.add_argument("--sample", type=int, default=0, help="只跑前 N 篇")
    args = ap.parse_args()

    idx = json.loads(IDX.read_text(encoding="utf-8"))
    items = [e for e in idx if e.get("bookid")]
    if args.sample:
        items = items[: args.sample]

    exact, token_index = build_mesh_index()
    log.error(f"[mesh] 加载 MeSH 术语 {len(exact):,} 个规范化键")

    meta_rows = []
    arch_rows = []
    nurs_rows = []
    stat = collections.Counter()
    cat_stat = collections.Counter()
    no_mesh = []

    for e in items:
        title = e["title"]
        status, audience = detect_status_audience(title)
        stat[status] += 1
        stat[audience] += 1

        clean = strip_markers(title)
        # 冒号前缀（如 'Anatomy, Head and Neck:'）单独也做一次匹配，补学科
        matches = match_mesh(clean, exact, token_index)
        prefix = ""
        if ":" in clean:
            prefix = clean.split(":", 1)[0].strip()
            pmatches = match_mesh(prefix, exact, token_index, max_hits=3)
            for r in pmatches:
                if r["ui"] not in {m["ui"] for m in matches}:
                    matches.append(r)

        mesh_out = []
        cats = set()
        for r in matches:
            trees = r.get("tree_numbers", [])
            cset = sorted({CAT_EN.get(t[0], t[0]) for t in trees if t})
            cats.update(cset)
            mesh_out.append({"ui": r["ui"], "name": r["name"],
                             "tree": trees, "cats": cset})
        if not mesh_out:
            no_mesh.append((e["bookid"], title))
        for c in cats:
            cat_stat[c] += 1

        row = {
            "bookid": e["bookid"], "title": title,
            "pmid": e.get("pmid"), "year": e.get("year"),
            "status": status, "audience": audience,
            "mesh": mesh_out, "categories": sorted(cats),
        }
        meta_rows.append(row)
        if status == "archived":
            arch_rows.append(row)
        if audience == "nursing":
            nurs_rows.append(row)

    n = len(items)
    hit = sum(1 for r in meta_rows if r["mesh"])
    log.info(f"=== 总篇数 {n} ===")
    log.info(f"状态: {dict(stat)}")
    log.info(f"受众: physician={stat['physician']} nursing={stat['nursing']}")
    log.info(f"MeSH 命中: {hit}/{n} = {hit/n*100:.1f}%  (未命中 {n-hit} 篇)")
    log.info(f"=== 命中 MeSH 数分布 ===")
    mc = collections.Counter(len(r['mesh']) for r in meta_rows if r['mesh'])
    for k in sorted(mc):
        log.info(f"  {k} 个: {mc[k]}")
    log.info(f"=== 学科大类命中频次（可多标签）===")
    for k, v in cat_stat.most_common():
        log.info(f"  {k}: {v}")
    log.info(f"=== 未命中样本（前 15）===")
    for bid, t in no_mesh[:15]:
        log.info(f"  {bid}  {t}")

    if not args.dry_run:
        OUT_META.write_text("\n".join(json.dumps(r, ensure_ascii=False) for r in meta_rows) + "\n", encoding="utf-8")
        OUT_ARCH.write_text(json.dumps(arch_rows, ensure_ascii=False, indent=1), encoding="utf-8")
        OUT_NURS.write_text(json.dumps(nurs_rows, ensure_ascii=False, indent=1), encoding="utf-8")
        log.info(f"[写盘] {OUT_META.name} ({n} 行)")
        log.info(f"[写盘] {OUT_ARCH.name} ({len(arch_rows)} 条)")
        log.info(f"[写盘] {OUT_NURS.name} ({len(nurs_rows)} 条)")


if __name__ == "__main__":
    setup_logging()
    sys.exit(main())
