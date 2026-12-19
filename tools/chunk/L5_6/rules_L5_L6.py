#!/usr/bin/env python3
"""rules_L5_L6.py — L5/L6 文献层区块规则（LIT-0~LIT-6），纯函数，不读写磁盘。

输入：`corpus/ingest/l{5,6}_literature/**/{PMCID}.txt` 的行列表（只读，不复制正文）。
输出：`list[Block]`（与 `segment/rules.py` 同构：一区块一行 + 一条 blank 集合行），
      供 `L5_6/detect_blocks_L5_L6.py` 落 A11（只记行区间，正文仍在 corpus）。

规则（据 349 篇实测结构，2026-10-29）：
  LIT-0 头部元数据：文件首部连续 `# ...` 块（含换行标题的第二行、`# Layer/# Disease/...`）
        → `boilerplate`；**取代 R-0**（文献头部是溯源信息，manifest 已记录，不进切片）。
  LIT-1 结构标题：`## 摘要` / `## 正文`（实测每篇各 1 个，无第三种 H2）→ `heading`。
  LIT-2 裸小节标题：短行（≤80 字符）、无句末标点、前后有空行、后续非空行 ≥100 字符
        → `heading`（文献小节名不限于 IMRaD，如 "Mechanisms connecting obesity and T2DM"）。
  LIT-3 参考文献：`References/REFERENCES/Bibliography/参考文献` 标题 + 其后 `[n]`/`1.` 条目
        → `references`（实测条目已被清洗掉，通常只剩标题；遇声明标题即止，不越界）。
  LIT-4 声明区：`Author contributions/Conflict of interest/Funding/Acknowledgements/
        Data availability/Ethics approval/Publisher's note/Footnotes/Abbreviations/
        Supplementary Materials/Associated Data/Source data/...`
        → `boilerplate`，两种形态：
        ① 尾部整块（后半部首个声明标题，且其后无正文小节标题）→ 该行至文末；
        ② 正文中部声明标题 + 紧随的**短行**（<120 字符，如缩略语表、图注说明）→ 遇长段落即止。
  LIT-5 图注/表标签/缩略语图例：`Figure 1`/`Table 2`/`Supplementary Material 4.` 等标签行，
        以及 `PE, premature ejaculation; ED, erectile dysfunction.` 图例行 → `boilerplate`。
  LIT-6 噪声残片：纯数字（引用角标残留 `5`/`8`）、≤3 字母孤立标记（`NR`）、`< 0.001`、
        LaTeX 残渣（`\\setlength{...}`）、纯标点残片（`).`/`.`）→ `boilerplate`。
  表格：`<table>...</table>` 原子块 → `table`，`rule_id=R-7`（沿用既有规则语义）。

不变量：内容块区间 ∪ blank 集合行 `line_ranges` = `[1, total_lines]` 且两两不交（I-16）；
        同输入逐字节一致（空行折叠顺序固定，复用 `segment/rules._merge`）。

复用边界（spec 0010 §6.0 C-1/C-3）：`Block`、`_merge`、`validate_blocks_coverage` 直接
`import` 自 `tools/chunk/segment/rules.py`，**不改原文件**。其中 `_merge` 为私有函数，
此处显式引用以保证「空行折叠 + 覆盖校验」单一事实源；若后续 `rules.py` 将其公开
（如 `merge_kinds`），本模块改为引用公开名即可（登记为技术债）。
本模块只产确定性规则结果（`LIT-*` / `R-7` / `default`）；审核结论（`review_*`）由 apply 阶段写回。

已知边界（不做确定性判定，交 ②/③ 审核或 Q16）：超长图注（>120 字符）会被判 body；
声明区尾部整块假设「后半部声明后无正文」，若原文把声明放在正文中间需人工排除表兜底。
"""
from __future__ import annotations

import re

from tools.chunk import config as chunk_config
from tools.chunk.segment.rules import (  # noqa: F401  （Block 由调用方按需使用）
    Block,
    BlockCoverageError,
    _merge as _merge_blocks,  # pyright: ignore[reportPrivateUsage]
    validate_blocks_coverage,
)

# ---------------------------------------------------------------- 规则正则

# LIT-0：文献头部元信息键（`# Disease: ...` 等）；Title 行本身无键名，靠「首部连续块」覆盖
HEADER_META_RE = re.compile(
    r"^#\s*(Layer|Disease|Year|Hit|Hit_Tier|Type|Source|Origin|Journal|License|"
    r"Reference_Role|Citations|PMID|PMCID)\s*:",
    re.IGNORECASE,
)
# 首部块内允许出现的形态：`# ...` 行，或标题换行产生的续行（无 `#`，且紧跟 `# Key:` 行）
HEADER_LINE_RE = re.compile(r"^#\s*\S")

# LIT-1：内容性结构标题（中文 markdown H2；实测仅「摘要」「正文」）
STRUCT_HEADING_RE = re.compile(r"^##\s*(摘要|正文|Abstract|ABSTRACT)\s*$")

# LIT-3：参考文献标题与条目
REF_HEADING_RE = re.compile(
    r"^(?:#{1,6}\s+)?(?:References?|Bibliography|参考文献)\s*[:.：]?$", re.I)
REF_ENTRY_RE = re.compile(
    r"^\[?\d{1,4}(?:\]|\)|\.(?!\d))\s*\S|^https?://|^doi\.org/", re.IGNORECASE)

# LIT-4：声明区标题（行级；大小写不敏感，允许尾随冒号/句点）
DECL_HEAD_RE = re.compile(
    r"^(?:author contributions?|authors'? contributions?|authors? contribution|"
    r"conflicts? of interest|competing interests?|declaration of (?:competing )?interests?|"
    r"declaration of interest|disclosure|funding|funding statement|"
    r"acknowledge?ments?|data availability(?: statement)?|availability of data|"
    r"ethics approval(?: and consent to participate)?|consent for publication|"
    r"informed consent|publisher[’']s note|supplementary materials?|associated data|"
    r"source data|footnotes?|abbreviations?|clinical trial registration|"
    r"registration number|conflict of interest statement)\s*[:.]?$",
    re.IGNORECASE,
)

# LIT-5：图/表/补充材料标签行、缩略语图例
FIG_LABEL_RE = re.compile(
    r"^(?:Figure|Fig\.?|FIGURE|Table|TABLE|Scheme|Chart|"
    r"Supplementary\s+(?:Material|Figure|Table|Data|Information|File)|"
    r"Extended Data\s+(?:Fig|Table))\b")
LEGEND_PAIR_RE = re.compile(r"(?:^|[;；]\s*)[A-Za-z][A-Za-z0-9()\u2010-\u2015'’ /.+-]{0,14},\s*[A-Za-z]")

# LIT-6：噪声残片
BARE_NUMBER_RE = re.compile(r"^\d{1,3}$")
BARE_TOKEN_RE = re.compile(r"^[A-Za-z]{1,3}$")
COMPARISON_RE = re.compile(r"^[<>≤≥=]\s*\d")
LATEX_RESIDUE_RE = re.compile(r"^\\[a-zA-Z]+\{?")
ALNUM_RE = re.compile(r"[0-9A-Za-z\u4e00-\u9fa5]")
SENTENCE_END_RE = re.compile(r"[.!?。！？;；,，:：]$")
BULLET_PREFIXES = ("•", "◦", "·", "- ", "* ", "– ", "— ", "|")

# LIT-2 编号小标题（`1. Introduction` / `4.1. IL-2 and BPH`）与 LIT-6 token 残片
NUMBERED_HEADING_RE = re.compile(r"^\d+(?:\.\d+)*[.)]?\s+\S")
CJK_RE = re.compile(r"[\u4e00-\u9fa5]")
ARROW_RE = re.compile(r"[\u2191\u2193\u2192\u2190]")
ALNUM_MIX_RE = re.compile(r"^(?=.*[A-Za-z])(?=.*\d)\S+$")
TOKEN_FRAGMENT_MAX_CHARS = 40
WORD_ONLY_RE = re.compile(r"[A-Za-z]+")
NON_LETTER_RE = re.compile(r"^[^A-Za-z\u4e00-\u9fa5]*$")
GLOSS_PAIR_RE = re.compile(r"^([^:：]{1,20})[:：]\s*\S")
STAT_LINE_MAX_CHARS = 200

# LIT-5 反例：`Table 1 summarizes …` / `Fig 3 shows …` 是正文引述句，不是图注
FIG_REF_SENTENCE_RE = re.compile(
    r"^(?:Table|Tab\.|Fig(?:ure)?|Scheme)\s*\d+[a-z]?\s+"
    r"(?:summariz\w*|provid\w*|show\w*|indicat\w*|present\w*|list\w*|"
    r"describ\w*|illustrat\w*|depict\w*)\b", re.IGNORECASE)
FIG_REF_MIN_CHARS = 40

# LIT-2：规范小节名（不依赖「后随长段」也能成立）
IMRAD_HEAD_RE = re.compile(
    r"^(?:introduction|background|methods?|materials and methods|results?|"
    r"discussion|conclusions?|limitations?|abstract|objectives?|aims?)$", re.IGNORECASE)
# LIT-6：平台 UI 噪声行（PMC/HTML 残留，整行精确匹配、长度受限）
UI_NOISE_LINES = frozenset({
    "shareable pdf", "supplementary", "supplementary material", "pubmed",
    "crossref", "google scholar", "full text", "download pdf", "view article",
    "open in new tab", "article", "pdf", "html", "metrics",
})
GLOSSARY_MAX_CHARS = 600

RULES_KEYS: tuple[str, ...] = (
    "rule_confidence",          # LIT-* 命中 confidence
    "header_max_lines",         # LIT-0：首部元信息块搜索上限
    "heading_max_chars",        # LIT-2：裸小节标题最大长度
    "heading_next_min_chars",   # LIT-2：紧跟段落最小长度
    "heading_lookahead",        # LIT-2：向后找首个非空行的窗口行数
    "decl_short_max_chars",     # LIT-4②：声明后短行块单行上限
    "decl_tail_ratio",          # LIT-4①：尾部整块起点最小相对位置
    "legend_max_chars",         # LIT-5：缩略语图例最大长度
)


def rules_config() -> dict[str, float | int]:
    """规则参数唯一事实源：`chunk_config.yaml → l5_6.rules`（经 `chunk.config` 进程缓存读取）。

    缺键直接抛 KeyError（不静默回落），保证「配置改了规则就跟着改」。
    """
    sec = (chunk_config.load().get("l5_6") or {}).get("rules") or {}
    missing = [k for k in RULES_KEYS if k not in sec]
    if missing:
        raise KeyError(f"chunk_config.yaml → l5_6.rules 缺键: {missing}")
    return {k: sec[k] for k in RULES_KEYS}


def _cfg(cfg: dict[str, float | int] | None) -> dict[str, float | int]:
    merged = dict(rules_config())
    if cfg:
        merged.update({k: v for k, v in cfg.items() if k in merged})
    return merged


# ---------------------------------------------------------------- 结构探测


def header_end_index(lines: list[str], cfg: dict[str, float | int] | None = None) -> int | None:
    """LIT-0：文献头部块末行（0-based，含）；无元信息键则 None。

    文首允许空行、L6 的 Layer 行、跨行标题和连续元信息。遇到段落边界停止。
    """
    limit = min(len(lines), int(_cfg(cfg)["header_max_lines"]))
    last = None
    in_title = False
    for i in range(limit):
        s = lines[i].strip()
        if not s and last is None and not in_title:
            continue
        if not s or s.startswith("##") or "<table" in s.lower():
            break
        if HEADER_META_RE.match(s):
            last = i
            in_title = False
        elif HEADER_LINE_RE.match(s):
            in_title = True
        elif not in_title or s.endswith((".", "?", "!", "。", "！", "？")):
            break
    return last


def is_numbered_heading(lines: list[str], index: int,
                        cfg: dict[str, float | int] | None = None) -> bool:
    """LIT-2 编号分支：`1. X` / `4.1. X` 形式的小节标题。

    与普通裸标题的差别：编号标题常**成链**出现（`4.` → `4.1.` → `4.2.`），链中每一行的
    下一个非空行仍是短标题，故不能只看「紧邻下一行是否长段」。这里允许跳过同形编号行，
    以「链尾后首个非空行 ≥ `heading_next_min_chars`」为准。
    """
    c = _cfg(cfg)
    s = lines[index].strip()
    if len(s) > int(c["heading_max_chars"]) or SENTENCE_END_RE.search(s):
        return False
    if index > 0 and lines[index - 1].strip():
        return False
    j = index + 1
    while j < len(lines):
        t = lines[j].strip()
        if not t:
            j += 1
            continue
        if (NUMBERED_HEADING_RE.match(t) and len(t) <= int(c["heading_max_chars"])
                and not SENTENCE_END_RE.search(t)):
            j += 1
            continue
        return len(t) >= int(c["heading_next_min_chars"])
    return False


def _is_token_fragment(s: str) -> bool:
    """LIT-6：表格/附录 token 残片（`Bra010949` / `NO↑` / `HIV,`）。

    判定：无空白、< `TOKEN_FRAGMENT_MAX_CHARS`、不含中文，且满足其一——
    含箭头、含数字、以 `,`/`;` 结尾、或「≤12 字符且非纯字母词」。
    含空白的正常短句、中文短句、纯字母词（`Note`/`RAAS`）均不动。
    """
    if not s or len(s) >= TOKEN_FRAGMENT_MAX_CHARS:
        return False
    if any(ch.isspace() for ch in s):
        return False
    if CJK_RE.search(s):
        return False
    if ARROW_RE.search(s):
        return True
    if any(ch.isdigit() for ch in s):
        return True
    if s.endswith((",", ";")):
        return True                       # 表格单元格常见尾随分隔符
    if len(s) <= 12 and not WORD_ONLY_RE.fullmatch(s):
        return True                       # 短符号混合串（纯字母词不判，避免误伤 Note/RAAS）
    return False


def _is_figure_reference(s: str) -> bool:
    """LIT-5 反例：图表编号后**直接跟动词**且成句的，是正文引述，不是图注。

    真图注形如 `Figure 1. Panel A shows …`（编号后紧跟句点/标题化短语），不匹配本式。
    """
    return len(s) >= FIG_REF_MIN_CHARS and bool(FIG_REF_SENTENCE_RE.match(s))


def is_figure_reference(s: str) -> bool:
    """公开别名：图表引述句判定（LIT-5 反例与 ⑤ Q11 豁免共用同一实现）。"""
    return _is_figure_reference(s)


def _is_stat_line(s: str) -> bool:
    """LIT-6：纯统计/编号残片（`19.97 ± 2.758 and 44.06,`、`C:33.6 ± 5.0`、`(2016) [ 36 ]`）。

    判定：无英文字母、无中文、含数字、长度 < `STAT_LINE_MAX_CHARS`。
    这类行只能是表格单元格/引用角标残留，不可能是正文。
    """
    if not s or len(s) >= STAT_LINE_MAX_CHARS:
        return False
    if CJK_RE.search(s):
        return False
    if not any(ch.isdigit() for ch in s):
        return False
    letters = sum(1 for ch in s if ch.isascii() and ch.isalpha())
    if letters > 4:
        return False
    digits = sum(1 for ch in s if ch.isdigit())
    if digits < 2:
        return False          # 单个数字（T2DM/P53）是合法短标题/术语，不算统计行
    return any(ch in "±<>~=" for ch in s) or bool(re.search(r"\d[^\d]+\d", s))


def _is_colon_glossary(s: str) -> bool:
    """LIT-5：`ABBR: expansion; ABBR2: …` 缩略语表（≥2 组、每组都是 `短标签: 内容`）。

    原 LIT-5 只认 `ABBR, expansion` 逗号形式；实测 91 篇用冒号形式，
    而散文式冒号列举（`The criteria were: (1) …; (2) …`）因键过长/无冒号而不命中。
    """
    if not s or len(s) > GLOSSARY_MAX_CHARS:
        return False
    parts = [p.strip() for p in s.split(";") if p.strip()]
    if len(parts) < 2:
        return False
    return all(GLOSS_PAIR_RE.match(p) for p in parts)


def is_bare_heading(lines: list[str], index: int, cfg: dict[str, float | int] | None = None) -> bool:
    """LIT-2：裸小节标题判定（确定性）。

    条件：非空；长度 ≤ `heading_max_chars`；无句末标点；不以 markdown/表格/列表/LaTeX 起头；
    非纯数字/≤3 字母标记/图注标签/参考文献条目；前一行是空行（或为首行）；
    向后 `heading_lookahead` 行内首个非空行长度 ≥ `heading_next_min_chars`。
    """
    c = _cfg(cfg)
    s = lines[index].strip()
    if not s or len(s) > int(c["heading_max_chars"]):
        return False
    if s.startswith("#") or s.startswith(BULLET_PREFIXES):
        return False
    if SENTENCE_END_RE.search(s):
        return False
    if FIG_LABEL_RE.match(s) or DECL_HEAD_RE.match(s) or REF_HEADING_RE.match(s):
        return False
    if _is_stat_line(s):
        return False
    if s.lower() in UI_NOISE_LINES:
        return False
    if IMRAD_HEAD_RE.match(s):
        return index == 0 or not lines[index - 1].strip()   # 规范小节名：只需前有空行
    if NUMBERED_HEADING_RE.match(s):
        # 编号形式单独判定：允许「1 → 2 → 2.1」标题链，链尾后首个非空行 ≥ 阈值
        return is_numbered_heading(lines, index, cfg)
    if (BARE_NUMBER_RE.match(s) or BARE_TOKEN_RE.match(s) or COMPARISON_RE.match(s)
            or LATEX_RESIDUE_RE.match(s) or REF_ENTRY_RE.match(s)):
        return False
    if not ALNUM_RE.search(s):
        return False
    if index > 0 and lines[index - 1].strip():
        return False
    look = int(c["heading_lookahead"])
    for j in range(index + 1, min(index + 1 + look, len(lines))):
        nxt = lines[j].strip()
        if nxt:
            return len(nxt) >= int(c["heading_next_min_chars"])
    return False


def declaration_start_index(lines: list[str], cfg: dict[str, float | int] | None = None) -> int | None:
    """LIT-4①：尾部声明区起点（0-based；无则 None）。

    与 `rules.back_matter_start_index` 同思路：只认后半部（≥ `decl_tail_ratio`）的声明标题，
    且其**之后不存在正文小节标题**（否则说明声明出现在正文中部，不整块吞掉）。
    """
    c = _cfg(cfg)
    total = len(lines)
    if total == 0:
        return None
    heads = {i for i in range(total) if is_bare_heading(lines, i, cfg)}
    floor = int(total * float(c["decl_tail_ratio"]))
    for i in range(total):
        if i < floor or not DECL_HEAD_RE.match(lines[i].strip()):
            continue
        if not any(j > i for j in heads):
            return i
    return None


# ---------------------------------------------------------------- 标注


def _mark_tables(lines: list[str], kinds: list[tuple[str, str, str, float, str]],
                 conf: float) -> None:
    """`<table>...</table>` 原子块 → `table`（沿用 R-7 语义；未闭合延伸至文末）。"""
    total = len(lines)
    i = 0
    while i < total:
        if "<table" in lines[i].lower():
            depth = 0
            j = i
            while j < total:
                low = lines[j].lower()
                depth += low.count("<table")
                depth -= low.count("</table>")
                if depth <= 0:
                    break
                j += 1
            end = min(j, total - 1)
            for k in range(i, end + 1):
                if lines[k].strip():
                    kinds[k] = ("table", "R-7", "rule", conf, "")
            i = end + 1
        else:
            i += 1


def _set(kinds: list[tuple[str, str, str, float, str]], index: int, ctype: str, rule: str, conf: float, *, force: bool = False) -> None:
    """仅在 body/default 上打标（`force=True` 时允许覆盖非 body 结论，用于引用/声明优先级）。"""
    if kinds[index][0] in {"blank", "table"}:
        return
    if kinds[index][:2] != ("body", "default") and not force:
        return
    kinds[index] = (ctype, rule, "rule", conf, "")


def segment_lines(lines: list[str], *, cfg: dict[str, float | int] | None = None) -> list[Block]:
    """文献层分区（LIT-0~LIT-6）→ 已合并、已校验覆盖的 `Block` 列表。"""
    total = len(lines)
    if total == 0:
        raise BlockCoverageError("空文档：0 行")
    c = _cfg(cfg)
    conf = float(c["rule_confidence"])

    kinds: list[tuple[str, str, str, float, str]] = [
        ("blank", "default", "rule", conf, "") if not ln.strip()
        else ("body", "default", "rule", conf, "") for ln in lines]

    # 表格优先（原子块，任何规则不得拆开）
    _mark_tables(lines, kinds, conf)

    # LIT-0 头部元数据块
    header_end = header_end_index(lines, cfg)
    if header_end is not None:
        for i in range(header_end + 1):
            _set(kinds, i, "boilerplate", "LIT-0", conf, force=True)

    # LIT-1/H2 结构标题，书目标题后续交给 LIT-3。
    for i, line in enumerate(lines):
        s = line.strip()
        if s.startswith("## "):
            rule = "LIT-1" if STRUCT_HEADING_RE.match(s) else "LIT-2"
            _set(kinds, i, "heading", rule, conf, force=True)

    # LIT-3 先判参考文献（编号条目不得被 LIT-2 编号分支抢走）
    # LIT-3 参考文献（标题 + 条目；遇声明标题或小节标题即止）
    for i, line in enumerate(lines):
        if kinds[i][0] == "table" or not REF_HEADING_RE.match(line.strip()):
            continue
        _set(kinds, i, "references", "LIT-3", conf, force=True)
        j = i + 1
        while j < total:
            s = lines[j].strip()
            if not s:
                j += 1
                continue
            if DECL_HEAD_RE.match(s) or REF_HEADING_RE.match(s) or s.startswith("## "):
                break
            if REF_ENTRY_RE.match(s) or BARE_NUMBER_RE.match(s):
                _set(kinds, j, "references", "LIT-3", conf)
                j += 1
                continue
            break

    # LIT-2 裸小节标题
    for i in range(total):
        if kinds[i][:2] == ("body", "default") and is_bare_heading(lines, i, cfg):
            _set(kinds, i, "heading", "LIT-2", conf)

    # LIT-4① 尾部声明整块
    decl_at = declaration_start_index(lines, cfg)
    if decl_at is not None:
        for i in range(decl_at, total):
            _set(kinds, i, "boilerplate", "LIT-4", conf)

    # LIT-4② 中部声明标题 + 紧随短行块（缩略语表、图注说明等），遇长段落即止
    # 短行块 ≥2 行才整体判 boilerplate（单行可能是真正的小节标题，留给 LIT-2）
    short_max = int(c["decl_short_max_chars"])
    for i, line in enumerate(lines):
        if not DECL_HEAD_RE.match(line.strip()):
            continue
        _set(kinds, i, "boilerplate", "LIT-4", conf, force=True)
        run: list[int] = []
        j = i + 1
        while j < total:
            s = lines[j].strip()
            if not s:
                j += 1
                continue
            if kinds[j][0] == "table" or len(s) >= short_max:
                break
            if REF_HEADING_RE.match(s) or s.startswith("## "):
                break          # 参考文献/结构标题另起一节，不属于声明短行块
            run.append(j)
            j += 1
        if len(run) >= 2:
            for k in run:
                _set(kinds, k, "boilerplate", "LIT-4", conf, force=True)

    # LIT-5 图/表标签 + 缩略语图例
    legend_max = int(c["legend_max_chars"])
    for i, line in enumerate(lines):
        s = line.strip()
        if not s:
            continue
        if (FIG_LABEL_RE.match(s) and len(s) <= legend_max
                and not _is_figure_reference(s)):
            _set(kinds, i, "boilerplate", "LIT-5", conf)
        elif (len(s) <= legend_max and ";" in s
              and len(LEGEND_PAIR_RE.findall(s)) >= 2) or _is_colon_glossary(s):
            _set(kinds, i, "boilerplate", "LIT-5", conf)

    # LIT-6 噪声残片
    for i, line in enumerate(lines):
        s = line.strip()
        if not s or kinds[i][0] == "table":
            continue
        if (BARE_NUMBER_RE.match(s) or BARE_TOKEN_RE.match(s)
                or COMPARISON_RE.match(s) or LATEX_RESIDUE_RE.match(s)
                or not ALNUM_RE.search(s) or _is_token_fragment(s) or _is_stat_line(s)
                or s.lower() in UI_NOISE_LINES):
            _set(kinds, i, "boilerplate", "LIT-6", conf)

    # 合并（空白折叠为一条 blank 集合行；复用既有实现，保证与 L1/L4 同构）
    blocks = _merge_blocks(kinds)
    validate_blocks_coverage(blocks, total)
    return blocks
