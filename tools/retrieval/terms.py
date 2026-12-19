"""N2 查询侧术语对齐。只改 query 串，不改索引、不改 userdict。

来源：L3 中英 jsonl。rag_config.retrieval.terms[0] 是主表（ICD-11），其后是开放表（Wikidata / HPO）。
加载规则：中文标题 ≥2 字、含汉字；二字专名保留（早泄/心衰/水肿）；二字泛词丢掉。
同名取更长中文优先；不把「高血压病」收成「高血压」。
来源门：主表先占坑；开放表只填未占跨度，且不扩方法学泛词；字母变体已覆盖的跨度开放表不再叠英文。
MeSH jsonl 无中文名，不做中文对齐。
"""
from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path

from tools.retrieval.query import RetrievalConfigError

# 扩写上限，避免 OR 再灌进一长串近义
MAX_EXTRA = 8
# 二字专名（早泄/水肿）要进 N2；单字仍丢掉
_MIN_ZH = 2
# 药名子串替换至少三字，避免「存在」这类二字词把整串译飞
_MIN_DRUG_ZH = 3

_GREEK = (
    ("α", "alpha"),
    ("β", "beta"),
    ("γ", "gamma"),
    ("δ", "delta"),
    ("μ", "mu"),
    ("κ", "kappa"),
)

_SPELL = (
    ("oedema", "edema"),
    ("ischaemic", "ischemic"),
    ("ischaemia", "ischemia"),
    ("haemoglobin", "hemoglobin"),
)

_HYPHEN_TOKEN = re.compile(r"[A-Za-z]{1,12}-\d+[A-Za-z0-9]*")
_EN_NAME = re.compile(r"(?<![A-Za-z])(alpha|beta|gamma|delta|mu|kappa)(?![A-Za-z])", re.I)
_GREEK_TOKEN = re.compile(r"[A-Za-z0-9\-]*[αβγδμκ][A-Za-z0-9αβγδμκ\-]*")
_REV = {en: ch for ch, en in _GREEK}

# 开放词表不扩：方法学 / 统计学 / 研究设计 / 学科总称 / 人口学泛称 / 上位类化学词（酶抑制剂）。
# 只拦开放表；主表（ICD）不套这道门。精确键 + 英文后缀，避免「青光眼」被 auc 子串误伤。
_OPEN_SKIP_ZH = frozenset(
    {
        "置信区间",
        "信賴區間",
        "置信水平",
        "临床试验",
        "臨床試驗",
        "荟萃分析",
        "系统评价",
        "系統評價",
        "生存分析",
        "统计量",
        "比值比",
        "患病率",
        "发病率",
        "队列研究",
        "定群研究",
        "群组研究",
        "诺贝尔奖",
        "諾貝爾獎",
        "老年人",
        "生物学",
        "生物學",
        "影像学",
        "影像學",
        "相关系数",
        "相關系數",
        "异质性",
        "酶抑制剂",
    }
)
_OPEN_SKIP_EN = frozenset(
    {
        "confidence interval",
        "clinical trial",
        "meta-analysis",
        "systematic review",
        "survival analysis",
        "statistic",
        "odds ratio",
        "incidence",
        "cohort study",
        "case-control study",
        "crossover study",
        "correlation",
        "heterogeneity",
        "nobel prize",
        "old age",
        "biology",
        "enzyme inhibitor",
    }
)
_OPEN_SKIP_EN_SUFFIX = (
    "clinical trial",
    "cohort study",
    "meta-analysis",
    "systematic review",
    "confidence interval",
)
_OPEN_SKIP_ZH_SUB = (
    "临床试验",
    "臨床試驗",
    "置信区间",
    "信賴區間",
    "荟萃分析",
    "系统评价",
)

# 二字泛词门（主表+开放表都套）：不是专名的人体构件、人群角色、ICD 章节上位类。
# 专名（早泄/心衰/水肿/胸闷/流感）不在此列。排外方法=中文键精确命中 ∪ 英文对照精确命中。
_SHORT_GENERIC_ZH = frozenset(
    {
        "患者",
        "病人",
        "人群",
        "儿童",
        "成人",
        "老人",
        "女性",
        "男性",
        "产妇",
        "婴儿",
        "细胞",
        "组织",
        "器官",
        "血液",
        "神经",
        "肌肉",
        "骨骼",
        "皮肤",
        "疾病",
        "肿瘤",
        "癌症",
        "感染",
        "炎症",
        "畸形",
        "损伤",
        "创伤",
        "中毒",
        "症状",
        "物质",
        "意识",
        "治疗",
        "诊断",
        "手术",
        "检查",
        "加害",
        "虐待",
        "睡眠",
    }
)
_SHORT_GENERIC_EN = frozenset(
    {
        "crowd",
        "patient",
        "cell",
        "cells",
        "neoplasm",
        "neoplasms",
        "substance",
        "substances",
        "consciousness",
        "disease",
        "diseases",
        "infection",
        "inflammation",
        "symptom",
        "symptoms",
        "treatment",
        "diagnosis",
        "organ",
        "tissue",
        "blood",
        "nerve",
        "muscle",
        "bone",
        "skin",
        "child",
        "adult",
        "male",
        "female",
        "assault",
        "maltreatment",
        "cancer",
        "sleep",
    }
)


@dataclass(frozen=True)
class TermTables:
    """N2 来源门：primary=ICD 主表，open=Wikidata/HPO。"""

    primary: dict[str, str] = field(default_factory=dict)
    open: dict[str, str] = field(default_factory=dict)


def _is_open_generic(zh: str, en: str) -> bool:
    """开放表方法学泛词。主表不走这里。"""
    if zh in _OPEN_SKIP_ZH:
        return True
    en_l = en.casefold()
    if en_l in _OPEN_SKIP_EN:
        return True
    if any(en_l.endswith(suf) for suf in _OPEN_SKIP_EN_SUFFIX):
        return True
    return any(sub in zh for sub in _OPEN_SKIP_ZH_SUB)


def _is_short_generic(zh: str, en: str) -> bool:
    """二字泛词。主表与开放表都丢，避免「细胞」「人群」灌进 OR。"""
    if len(zh) != _MIN_ZH:
        return False
    if zh in _SHORT_GENERIC_ZH:
        return True
    return en.casefold().strip() in _SHORT_GENERIC_EN


def _load_table(path: Path, *, skip_generic: bool) -> dict[str, str]:
    """读一份 jsonl。skip_generic 只给开放表。"""
    if not path.is_file():
        raise RetrievalConfigError(f"术语表不存在: {path}")
    rows: list[tuple[str, str]] = []
    n = 0
    with path.open(encoding="utf-8") as fh:
        for line in fh:
            line = line.strip()
            if not line:
                continue
            rec = json.loads(line)
            code = str(rec.get("code") or rec.get("id") or "")
            if code.startswith("X"):
                continue
            zh = str(rec.get("title_zh") or "").strip()
            en = str(rec.get("title_en") or "").strip()
            if len(zh) < _MIN_ZH or not en:
                continue
            if not any("\u4e00" <= c <= "\u9fff" for c in zh):
                continue
            if _is_short_generic(zh, en):
                continue
            if skip_generic and _is_open_generic(zh, en):
                continue
            rows.append((zh, en))
            n += 1
    if n == 0:
        raise RetrievalConfigError(f"术语表无中英对照: {path}")
    rows.sort(key=lambda x: len(x[0]), reverse=True)
    out: dict[str, str] = {}
    for zh, en in rows:
        out.setdefault(zh, en)
    return out


def load_glossary(path: Path) -> dict[str, str]:
    """读一份 jsonl：title_zh → title_en。同名取更长的中文标题优先写入。单表当主表，不套开放泛词门。"""
    return _load_table(path, skip_generic=False)


def load_glossaries(paths: list[Path] | None) -> TermTables:
    """paths[0] 主表（ICD），其后开放表。开放表去掉泛词。不 stem「病」。

    不把「高血压病」收成「高血压」：那是剥字，不是词表里已有的短标题。
    若 Wikidata 自己有「高血压」这一条，则作为开放表独立键保留。
    ICD 的 XA/XM 等 X 开头扩展码仍跳过。
    """
    if paths is None:  # 显式未装术语层。已配置的路径缺件仍须报错。
        return TermTables()
    if not paths:
        raise RetrievalConfigError("术语表路径为空")
    versions = []
    for path in paths:
        try:
            st = path.stat()
        except FileNotFoundError as exc:
            raise RetrievalConfigError(f"术语表不存在: {path}") from exc
        versions.append((path.resolve(), st.st_ino, st.st_size, st.st_mtime_ns, st.st_ctime_ns))
    cached = _versioned_glossaries(tuple(versions))
    return TermTables(primary=cached.primary.copy(), open=cached.open.copy())


@lru_cache(maxsize=2)
def _versioned_glossaries(versions: tuple[tuple[Path, int, int, int, int], ...]) -> TermTables:
    """词表顺序和文件版本共同决定映射。只复用公共术语，不存用户查询。"""
    paths = [version[0] for version in versions]
    primary = _load_table(paths[0], skip_generic=False)
    extra: dict[str, str] = {}
    for path in paths[1:]:
        table = _load_table(path, skip_generic=True)
        for zh, en in table.items():
            extra.setdefault(zh, en)
    return TermTables(primary=primary, open=extra)


def _letter_extras(text: str) -> tuple[list[str], list[tuple[int, int]]]:
    """只改含希腊字母或连字符的短 token，不把整句中文复制进去。同时返回这些 token 的跨度。"""
    extra: list[str] = []
    spans: list[tuple[int, int]] = []
    for m in _GREEK_TOKEN.finditer(text):
        tok = m.group()
        folded = tok
        for ch, en in _GREEK:
            if ch in folded:
                folded = folded.replace(ch, en)
        if folded != tok:
            extra.append(folded)
            spans.append(m.span())
    for m in _EN_NAME.finditer(text):
        ch = _REV.get(m.group(1).casefold())
        if not ch:
            continue
        a, b = m.span()
        while a > 0 and (text[a - 1].isalnum() or text[a - 1] == "-"):
            a -= 1
        while b < len(text) and (text[b].isalnum() or text[b] == "-"):
            b += 1
        extra.append(text[a:b].replace(m.group(1), ch))
        spans.append((a, b))
    for m in _HYPHEN_TOKEN.finditer(text):
        extra.append(m.group().replace("-", ""))
        spans.append(m.span())
    return extra, spans


def _spell_extras(phrases: list[str]) -> list[str]:
    extra: list[str] = []
    for p in phrases:
        low = p.casefold()
        for uk, us in _SPELL:
            if uk in low:
                extra.append(re.sub(uk, us, p, flags=re.I))
            elif us in low:
                extra.append(re.sub(us, uk, p, flags=re.I))
    return extra


def _span_extras(text: str, glossary: dict[str, str], occupied: bytearray) -> list[str]:
    """最长子串占坑。已占用的跨度不再写入。"""
    hits: list[tuple[int, int, str]] = []
    for zh, en in glossary.items():
        start = 0
        while True:
            i = text.find(zh, start)
            if i < 0:
                break
            hits.append((i, i + len(zh), en))
            start = i + 1
    hits.sort(key=lambda h: (-(h[1] - h[0]), h[0]))
    extras: list[str] = []
    for a, b, en in hits:
        if any(occupied[a:b]):
            continue
        occupied[a:b] = b"\x01" * (b - a)
        extras.append(en)
    return extras


def align_drug_name(name: str, tables: TermTables | None = None) -> str:
    """药名查找键：中文词表命中则换成对应英文，不把原文追加在后面。

    与 align_query 不同：检索要 OR 中英，药名要对 A4 entity_keys 精确相等。
    整串等于词表中文键则直接换；否则只取 ≥3 字的最长中文子串。
    一次只取一条英文；两个药应分两次 fetch_safety。
    """
    raw = (name or "").strip()
    if not raw or tables is None:
        return raw
    glossary: dict[str, str] = {}
    for zh, en in tables.primary.items():
        if _is_short_generic(zh, en):
            continue
        glossary[zh] = en
    for zh, en in tables.open.items():
        if _is_open_generic(zh, en) or _is_short_generic(zh, en):
            continue
        glossary.setdefault(zh, en)

    def _en(text: str) -> str:
        return " ".join(text.split()).strip("-")

    if raw in glossary:
        en = _en(glossary[raw])
        return en if len(en) >= 2 else raw
    long_map = {zh: en for zh, en in glossary.items() if len(zh) >= _MIN_DRUG_ZH}
    extras = _span_extras(raw, long_map, bytearray(len(raw)))
    if not extras:
        return raw
    en = _en(extras[0])
    return en if len(en) >= 2 else raw


def align_query(text: str, tables: TermTables | None = None) -> str:
    """在原文后追加英文对照与字母变体。已出现在原文中的串不重复追加。

    主表先占坑；字母变体跨度再占坑；开放表只填剩余跨度，且跳过方法学泛词。
    """
    raw = text.strip()
    if not raw:
        return raw
    primary = {
        zh: en
        for zh, en in (tables.primary if tables else {}).items()
        if not _is_short_generic(zh, en)
    }
    extra_map = {
        zh: en
        for zh, en in (tables.open if tables else {}).items()
        if not _is_open_generic(zh, en) and not _is_short_generic(zh, en)
    }
    extra: list[str] = []
    letter, letter_spans = _letter_extras(raw)
    extra.extend(letter)
    occupied = bytearray(len(raw))
    extra.extend(_span_extras(raw, primary, occupied))
    for a, b in letter_spans:
        occupied[a:b] = b"\x01" * (b - a)
    extra.extend(_span_extras(raw, extra_map, occupied))
    extra.extend(_spell_extras(extra))
    seen = {raw.casefold()}
    kept: list[str] = []
    for item in extra:
        s = " ".join(item.split()).strip("-")
        if len(s) < 2:
            continue
        key = s.casefold()
        if key in seen or s == raw:
            continue
        seen.add(key)
        kept.append(s)
        if len(kept) >= MAX_EXTRA:
            break
    if not kept:
        return raw
    return raw + " " + " ".join(kept)
