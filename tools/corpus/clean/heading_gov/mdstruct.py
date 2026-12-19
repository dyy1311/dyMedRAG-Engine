#!/usr/bin/env python3
"""mdstruct.py —— markdown 标题结构解析 / 目录解析 / wiki 树仿真。

纯标准库之外的依赖仅用于 yaml 配置读取。
"""
from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass, field
from typing import Iterable

# ---------------------------------------------------------------- 基础解析

HEAD_RE = re.compile(r'^(#{1,6})[ \t]+(\S.*?)[ \t]*$')
FENCE_RE = re.compile(r'^\s*(```|~~~)')

# 目录行：标题后跟页码（…… 12 / ....12 / …12）
PAGE_TAIL_RE = re.compile(r'[\s.．·…⋯]*\s*(\d{1,4})\s*$')
DOTS_RE = re.compile(r'(\.{3,}|…{2,}|⋯{2,}|·{3,}|．{3,})')


def norm_title(s: str) -> str:
    """标题归一化：NFKC、去空白、去页码、统一标点，用于跨结构匹配。"""
    s = unicodedata.normalize('NFKC', s)
    s = s.replace('\u3000', ' ')
    # 去掉目录页码尾巴（先去掉点线再匹配）
    s = re.sub(r'(\.{3,}|…{2,}|⋯{2,}|·{3,}|．{3,})\s*\d{0,4}\s*$', '', s)
    s = re.sub(r'\s+\d{1,4}\s*$', '', s)
    s = s.replace('|', '').replace('｜', '')
    s = re.sub(r'^\s*\d+[\.\)、]\s*', '', s)      # 去掉行首编号 1. / 2)
    s = re.sub(r'[\s\u3000]+', '', s)
    s = re.sub(r'[，,。．\.、；;：:？！?!“”"\'‘’（）()【】\[\]《》<>—\-－_~]', '', s)
    return s.lower()


def loose_key(s: str) -> str:
    """更宽松的匹配键：在 norm_title 基础上再剥掉 "Chapter N:" / "第N章" 前缀。"""
    t = norm_title(s)
    t = re.sub(r'^(?:chapter|part|unit)\d+', '', t)
    t = re.sub(r'^第[一二三四五六七八九十百零〇\d]+[章篇节]', '', t)
    t = re.sub(r'^\d+', '', t)          # "1 | THE STUDY OF LIFE" -> "thestudyoflife"
    return t.lstrip(':_-·.,、)(][')




def is_page_tail(line: str) -> bool:
    """行尾是否像目录页码。"""
    return bool(DOTS_RE.search(line) and PAGE_TAIL_RE.search(line))


@dataclass
class Head:
    idx: int          # 在 heads 里的序号
    lineno: int       # 0-based 行号
    level: int        # 原始 # 数
    text: str         # 原始标题文本
    new_level: int | None = None   # 输出层级；0 = 降为正文；None = 未处理
    action: str = ''               # 说明，用于报告
    keep_raw: str = ''             # 需要替换成的原始行（如列表项）
    inserted: bool = False         # 是否由目录回填插入

    @property
    def key(self) -> str:
        return norm_title(self.text)


@dataclass
class Doc:
    path: str
    lines: list[str]
    heads: list[Head]
    fence_lines: set[int]

    @classmethod
    def load(cls, path: str) -> 'Doc':
        with open(path, encoding='utf-8', errors='replace') as f:
            lines = f.read().splitlines()
        return cls.from_lines(path, lines)

    @classmethod
    def from_lines(cls, path: str, lines: list[str]) -> 'Doc':
        """按给定行重建索引（重排后行号全变，必须重新解析）。"""
        heads: list[Head] = []
        fences: set[int] = set()
        in_fence = False
        for i, ln in enumerate(lines):
            if FENCE_RE.match(ln):
                in_fence = not in_fence
                fences.add(i)
                continue
            if in_fence:
                fences.add(i)
                continue
            m = HEAD_RE.match(ln)
            if m:
                heads.append(Head(len(heads), i, len(m.group(1)), m.group(2).strip()))
        return cls(path, lines, heads, fences)

    def head_at(self, lineno: int) -> Head | None:
        for h in self.heads:
            if h.lineno == lineno:
                return h
        return None

    def block_range(self, h: Head) -> tuple[int, int]:
        """h 的块范围 [start, end)：从标题行到下一个标题行（不含）。"""
        j = h.idx + 1
        end = self.heads[j].lineno if j < len(self.heads) else len(self.lines)
        return h.lineno, end


# ---------------------------------------------------------------- 目录解析

TOC_MARKER = re.compile(
    r'^\s*#{0,6}\s*(目\s*录|目\s*次|TABLE\s+OF\s+CONTENTS|CONTENTS|Contents)\s*$')
# 目录条目：以页码收尾
TOC_LINE = re.compile(r'[.．·…⋯]{2,}\s*\d{1,4}\s*$|^\s*\S.*?\s{2,}\d{1,4}\s*$')


def looks_like_toc_line(line: str) -> bool:
    t = line.strip()
    if not t or len(t) > 80:
        return False
    if t.endswith(('。', '，', '；')) or ('。' in t and len(t) > 40):
        return False
    if t.startswith(('![', '<!--', '|', '>')):
        return False
    if re.search(r'[.．·…⋯]{2,}\s*\d{1,4}\s*$', t):     # …… 12  /  ....12
        return True
    if re.search(r'\s{2,}\d{1,4}\s*$', t):              # 标题    12
        return True
    if re.search(r'[\u4e00-\u9fff]\s*\d{1,4}\s*$', t) and len(t) < 60 \
            and re.match(r'^(第\s*[一二三四五六七八九十百零〇\d]+\s*[章篇节]|[一二三四五六七八九十]+[、.]|'
                         r'\d+(\.\d+)*\.?\s|\（[一二三四五六七八九十]+\）|CHAPTER|Chapter|UNIT|Unit)', t):
        return True
    return False


def find_body_start(lines: list, search_from: int = 0, min_para: int = 200,
                    lookahead: int = 8) -> int:
    """正文起点判定：第一个「后面 8 个非空行内出现成段正文」的标题行。

    依据：封面 / 编委 / 目录 / 序言 是短行堆叠；真章、真节后面一定跟成段正文。
    """
    n = len(lines)
    for i in range(search_from, n):
        m = HEAD_RE.match(lines[i])
        if not m:
            continue
        seen = 0
        for j in range(i + 1, min(n, i + 40)):
            t = lines[j].strip()
            if not t:
                continue
            if HEAD_RE.match(lines[j]):
                break
            if t.startswith(('![', '|', '<!--')):
                seen += 1
                continue
            if len(t) >= min_para:
                return i
            seen += 1
            if seen > lookahead:
                break
    return 0


def detect_toc(lines: list, min_density: float = 0.30, max_gap: int = 14,
               search_from: int = 0, search_to: int | None = None):
    """自动探测目录块：从「目录/Contents」标记起，到页码密度崩掉为止。

    返回 (marker_idx, body_start, toc_lines_count, density)。marker_idx=-1 表示未找到。
    """
    n = len(lines)
    search_to = n if search_to is None else min(search_to, n)
    marker = -1
    for i in range(search_from, search_to):
        if TOC_MARKER.match(lines[i]):
            marker = i
            break
    if marker < 0:
        return -1, -1, 0, 0.0
    last_hit = marker
    gap = 0
    hits = 0
    counted = 0
    for i in range(marker, min(search_to, marker + 2000)):
        t = lines[i].strip()
        if not t:
            continue
        counted += 1
        if looks_like_toc_line(lines[i]):
            last_hit = i
            hits += 1
            gap = 0
        else:
            gap += 1
            if gap > max_gap and i - last_hit > max_gap:
                break
    density = hits / counted if counted else 0.0
    body = last_hit + 1
    while body < n and not lines[body].strip():
        body += 1
    return marker, body, hits, density


@dataclass
class TocEntry:
    level: int        # 1=篇/章, 2=节, 3=小节
    title: str        # 归一化标题
    raw: str
    lineno: int

    @property
    def key(self) -> str:
        return self.title


def parse_toc(lines: Iterable[str], start_pat: re.Pattern, end_pat: re.Pattern,
              level_rules: list[tuple[re.Pattern, int]],
              max_span: int = 900) -> tuple[list[TocEntry], int, int]:
    """解析目录块。返回 (entries, start_idx, end_idx)，end_idx 为正文起点（不含）。

    level_rules 按顺序匹配，决定 entry 的层级。
    """
    lines = list(lines)
    start = None
    for i, ln in enumerate(lines):
        if start_pat.search(ln):
            start = i
            break
    if start is None:
        return [], -1, -1
    end = len(lines)
    for i in range(start + 1, min(len(lines), start + max_span)):
        if end_pat.search(lines[i]):
            end = i
            break
    entries: list[TocEntry] = []
    for i in range(start + 1, end):
        raw = lines[i].strip()
        if not raw or raw.startswith('![') or raw.startswith('<!--'):
            continue
        txt = HEAD_RE.sub(lambda m: m.group(2), raw)
        for pat, lvl in level_rules:
            if pat.search(txt):
                entries.append(TocEntry(lvl, norm_title(txt), txt, i))
                break
    return entries, start, end


# ---------------------------------------------------------------- wiki 树仿真

# 与 tools/vector/structure.py 的判定口径对齐（README §二）
_W_CH = re.compile(r'^(?:第\s*[一二三四五六七八九十百零〇\d]+\s*[章篇部]|(?:chapter|part|unit)\s+\d+)', re.I)
_W_N3 = re.compile(r'^\d+\.\d+\.\d+')
_W_N2 = re.compile(r'^\d+\.\d+(?:\s|$)')
_W_N1 = re.compile(r'^\d+\.[\s、]')


def wiki_level(hashes: int, text: str) -> int:
    """按 README §二 判定顺序给出 unit_level。"""
    t = text.strip()
    # 1. 章模式
    if _W_CH.match(t):
        short = bool(re.match(r'^(chapter|part|unit)\s+\d+$', t, re.I)) or bool(
            re.match(r'^第\s*[一二三四五六七八九十百零〇\d]+\s*[章篇部]$', t))
        if hashes <= 1 or not short:
            return 1
    # 2. 按 # 数
    if hashes:
        return 1 if hashes == 1 else (2 if hashes == 2 else 3)
    # 3. 无 # 时按编号
    if _W_N3.match(t):
        return 3
    if _W_N2.match(t):
        return 2
    if _W_N1.match(t):
        return 1
    # 4. 其余
    return 2


def simulate(lines: list[str], include_bare: bool = True) -> list[tuple[int, int, str]]:
    """仿真 A11 + structure.py 会得到的 (level, lineno, text) 序列。

    include_bare=True 时，额外把"没有 # 但像被误判为 heading 的裸行"也计入，
    用于估计残留假章风险（这些是告警，不是确定命中）。
    """
    out = []
    in_fence = False
    for i, ln in enumerate(lines):
        if FENCE_RE.match(ln):
            in_fence = not in_fence
            continue
        if in_fence:
            continue
        m = HEAD_RE.match(ln)
        if m:
            out.append((wiki_level(len(m.group(1)), m.group(2)), i, m.group(2).strip()))
            continue
        if include_bare:
            t = ln.strip()
            if not t or len(t) > 80:
                continue
            if _W_N1.match(t) or re.match(r'^\d+\.\d+(\.\d+)?\s+\S', t):
                if not t.endswith(('。', '，', '；', '：', ',', '.', ';')):
                    out.append((wiki_level(0, t), i, t))
    return out
