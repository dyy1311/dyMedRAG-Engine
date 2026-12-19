"""叶子内字符打包：按层窗口合并/切开，共享 overlap，保护列表与公式。

L1/L4：合并下限 500；目标 600–800；正文上限 800；共享约 100。
L5/L6：叶内 >1200 才切；「摘要」叶整段不切；切开时共享约 100。
不跨叶；表格整表；单句超上限不切。
"""
from __future__ import annotations

import re
from dataclasses import dataclass

# 句末：中英句号/问叹/分号。中文后常无空白；英文后吃掉空白
_SENT_END = re.compile(r"[。！？；]|(?<=[.!?])(?:\s+|$)")
# 编号/项目列表行
_LIST_LINE = re.compile(
    r"^\s*(?:[-*+]|[0-9]{1,3}[.)、]|[（(][0-9]{1,3}[）)]|[一二三四五六七八九十]+[、.])\s+\S"
)
# 成段公式：$$ ... $$ 或单行以 $$ 包裹
_FORMULA_LINE = re.compile(r"^\s*\$\$.*\$\$\s*$")
_FORMULA_OPEN = re.compile(r"^\s*\$\$")
_FORMULA_CLOSE = re.compile(r"\$\$\s*$")


@dataclass(frozen=True)
class PackProfile:
    """一层打包窗口。"""

    name: str
    max_chars: int
    overlap_chars: int
    merge_min: int | None  # None = 不做 500 合并（L5/L6）
    target_lo: int | None
    target_hi: int | None


PROFILE_L1_L4 = PackProfile(
    name="l1_l4",
    max_chars=800,
    overlap_chars=100,
    merge_min=500,
    target_lo=600,
    target_hi=800,
)
PROFILE_L5_L6 = PackProfile(
    name="l5_l6",
    max_chars=1200,
    overlap_chars=100,
    merge_min=None,
    target_lo=None,
    target_hi=None,
)

PROFILES = {
    "l1_l4": PROFILE_L1_L4,
    "l5_l6": PROFILE_L5_L6,
}


@dataclass
class PackedSpan:
    """一块打包结果（相对叶子拼接正文的字符区间，附行号）。"""

    text: str
    line_start: int
    line_end: int
    content_type: str  # body | table


def profile_for_layer(layer: str) -> PackProfile:
    """L1/L4 → l1_l4；L5/L6 → l5_l6。"""
    if layer in ("L5", "L6"):
        return PROFILE_L5_L6
    return PROFILE_L1_L4


def is_list_line(line: str) -> bool:
    return bool(_LIST_LINE.match(line))


def is_formula_line(line: str) -> bool:
    return bool(_FORMULA_LINE.match(line))


def _sentence_ends(text: str) -> list[int]:
    """返回可切点（下一句起点下标）。含 len(text) 作为哨兵。"""
    ends = [m.end() for m in _SENT_END.finditer(text)]
    if not ends or ends[-1] != len(text):
        ends.append(len(text))
    return ends


def _protected_ranges(text: str) -> list[tuple[int, int]]:
    """正文内不可从中间切开的区间（列表连续段、$$ 公式）。"""
    lines = text.split("\n")
    ranges: list[tuple[int, int]] = []
    offset = 0
    i = 0
    while i < len(lines):
        line = lines[i]
        line_len = len(line)
        # 多行 $$ ... $$
        if _FORMULA_OPEN.match(line) and not _FORMULA_LINE.match(line):
            start = offset
            j = i
            end = offset + line_len
            j += 1
            pos = end + 1
            while j < len(lines):
                end = pos + len(lines[j])
                if _FORMULA_CLOSE.search(lines[j]):
                    ranges.append((start, end))
                    i = j
                    offset = end + 1
                    break
                pos = end + 1
                j += 1
            else:
                ranges.append((start, end))
                offset = end + 1
            i += 1
            continue
        if _FORMULA_LINE.match(line):
            ranges.append((offset, offset + line_len))
            offset += line_len + 1
            i += 1
            continue
        if is_list_line(line):
            start = offset
            end = offset + line_len
            j = i + 1
            pos = end + 1
            while j < len(lines) and is_list_line(lines[j]):
                end = pos + len(lines[j])
                pos = end + 1
                j += 1
            ranges.append((start, end))
            i = j
            offset = end + 1
            continue
        offset += line_len + 1
        i += 1
    return ranges


def _in_protected(pos: int, ranges: list[tuple[int, int]]) -> tuple[int, int] | None:
    for lo, hi in ranges:
        if lo < pos < hi:
            return lo, hi
    return None


def _best_cut(text: str, preferred: int, max_chars: int,
              protected: list[tuple[int, int]]) -> int:
    """在 preferred 附近找句界切点，避开保护区。"""
    if preferred >= len(text):
        return len(text)
    ends = _sentence_ends(text)
    # 优先 ≤ preferred 且尽量靠近；不超过 max_chars
    candidates = [e for e in ends if 0 < e <= max_chars]
    if not candidates:
        # 单句超上限：整句保留
        nxt = next((e for e in ends if e > 0), len(text))
        return nxt
    # 选最接近 preferred 且 ≤ preferred 的；若 preferred 前无切点，取第一个 ≤ max
    before = [e for e in candidates if e <= preferred]
    cut = before[-1] if before else candidates[0]
    hit = _in_protected(cut, protected)
    if hit is not None:
        lo, hi = hit
        # 整段保护区一起带走（允许超长）
        if hi <= len(text):
            return hi if lo < preferred or lo == 0 else lo
    return cut


def _overlap_start(text: str, cut: int, overlap: int,
                   protected: list[tuple[int, int]]) -> int:
    """下一块起点：cut 前回退约 overlap，对齐句首。"""
    if cut <= 0 or overlap <= 0:
        return cut
    target = max(0, cut - overlap)
    ends = [0] + _sentence_ends(text)
    # 取 ≤ target 的最近句首（即上一句末）
    starts = [0] + ends[:-1]
    before = [s for s in starts if s <= target]
    start = before[-1] if before else 0
    hit = _in_protected(start, protected)
    if hit is not None:
        return hit[0]
    return start


def _joined_with_line_map(parts: list[tuple[str, int, int]]) -> tuple[str, list[int]]:
    """拼接多段正文，并按各段自己的 ingest 行号做字符→行映射。

    段与段之间只插一个换行（跳过的非 body 行不进正文）。
    因此不能把拼接后的换行当成连续 ingest 行号。
    """
    pieces: list[str] = []
    mapping: list[int] = []
    for i, (text, ls, _le) in enumerate(parts):
        if i:
            pieces.append("\n")
            mapping.append(mapping[-1] if mapping else ls)
        pieces.append(text)
        mapping.extend(_char_to_line(text, ls))
    return "".join(pieces), mapping


def split_body(text: str, line_start: int, line_end: int,
               profile: PackProfile, *, never_split: bool = False,
               line_of: list[int] | None = None) -> list[PackedSpan]:
    """按窗口切开一块正文；短文整块；单句超限不切。"""
    if not text:
        return []
    if never_split or len(text) <= profile.max_chars:
        return [PackedSpan(text, line_start, line_end, "body")]

    protected = _protected_ranges(text)
    if line_of is None:
        line_of = _char_to_line(text, line_start)
    if len(line_of) != len(text):
        raise ValueError(
            f"line_of 长度 {len(line_of)} 与正文 {len(text)} 不一致"
        )
    chunks: list[PackedSpan] = []
    pos = 0
    while pos < len(text):
        remain = text[pos:]
        if len(remain) <= profile.max_chars:
            span = remain
            end = len(text)
        else:
            preferred = profile.target_hi or profile.max_chars
            preferred = min(preferred, profile.max_chars)
            # 相对 remain 的切点
            local_prot = [(lo - pos, hi - pos) for lo, hi in protected if hi > pos]
            cut_local = _best_cut(remain, preferred, profile.max_chars, local_prot)
            end = pos + cut_local
            span = text[pos:end]
        ls = line_of[pos]
        le = line_of[max(pos, end - 1)]
        chunks.append(PackedSpan(span, ls, le, "body"))
        if end >= len(text):
            break
        # 下一块带 overlap
        next_start = _overlap_start(text, end, profile.overlap_chars, protected)
        if next_start <= pos:
            next_start = end  # 防止死循环
        pos = next_start
    return chunks


def _char_to_line(text: str, line_start: int) -> list[int]:
    """每个字符对应的 1-based 行号（含换行符归属下一逻辑：换行属当前行）。"""
    mapping = [line_start] * len(text)
    line = line_start
    for i, ch in enumerate(text):
        mapping[i] = line
        if ch == "\n":
            line += 1
    return mapping


def pack_leaf_segments(
    segments: list[tuple[str, int, int, str]],
    profile: PackProfile,
    *,
    never_split: bool = False,
) -> list[PackedSpan]:
    """叶子内按序打包。(text, line_start, line_end, content_type) → PackedSpan 列表。

    表格整表一块，打断正文合并。正文段先按行拼成缓冲，再按窗口切。
    L1/L4：多段短正文合并到 merge_min；整叶不足 merge_min 仍整叶一块。
    """
    out: list[PackedSpan] = []
    body_parts: list[tuple[str, int, int]] = []

    def flush_body():
        nonlocal body_parts
        if not body_parts:
            return
        joined, line_of = _joined_with_line_map(body_parts)
        ls = body_parts[0][1]
        le = body_parts[-1][2]
        body_parts = []
        if never_split:
            out.append(PackedSpan(joined, ls, le, "body"))
            return
        # L5/L6：不足 max 整叶；L1/L4：不足 max 也整叶（短叶 / 已合并）
        if len(joined) <= profile.max_chars:
            out.append(PackedSpan(joined, ls, le, "body"))
            return
        out.extend(split_body(
            joined, ls, le, profile, never_split=False, line_of=line_of
        ))

    for text, ls, le, ctype in segments:
        if ctype == "table":
            flush_body()
            out.append(PackedSpan(text, ls, le, "table"))
            continue
        # body：L1/L4 合并策略——持续追加，直到缓冲达到 target 或遇表
        if profile.merge_min is None:
            body_parts.append((text, ls, le))
            continue
        # 有合并下限：先追加，若已达 max 则切开
        tentative = ("\n".join([p[0] for p in body_parts] + [text])
                     if body_parts else text)
        if body_parts and len(tentative) > profile.max_chars:
            # 当前缓冲先落盘（可能再切），本段重新开缓冲
            flush_body()
            body_parts = [(text, ls, le)]
            if len(text) > profile.max_chars:
                flush_body()
            continue
        body_parts.append((text, ls, le))
        # 达到目标上限附近且 ≥ merge_min：可以落一块，为后续留空间
        # 简化：只在超 max 时切；短叶整叶在最终 flush 处理
    flush_body()
    return out
