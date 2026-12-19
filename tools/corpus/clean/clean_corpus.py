#!/usr/bin/env python3
"""clean_corpus.py — 语料清洗模块（正则去乱码 + 结构化清洗 + 质量指标）

清洗行为：
  B-1 移除控制字符（保留 \\t\\n\\r）
  B-2 移除零宽字符
  B-3 规范化空白（多空格→单空格，多空行→双空行，行首尾去空格）
  B-4 合并行尾连字符断词
  B-5 移除导航/模板噪声行
  B-6 保留图片引用占位符 ![](images/...)
  B-7 保留标题层级 #/##/###

质量指标：
  noise_ratio() — 乱码字符占比（replacement char / 控制字符 / 私有区）

用法：
  python tools/corpus/clean/clean_corpus.py <输入.md|.txt> <输出路径>     # 命令行单文件清洗
  或作为模块 import：from tools.clean_corpus import clean_text, noise_ratio
"""
import os
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT))

from tools.corpus.clean.text_patterns import FIGURE_PROSE, NUMBERED_OVERVIEW, UI_LINE  # noqa: E402
from tools.corpus.log import get_logger, setup_logging  # noqa: E402
log = get_logger(__name__)


# 控制字符（保留 \t\n\r）
CONTROL_CHARS = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")
# 零宽字符（含 BOM \ufeff、LRM/RLM 等）
ZERO_WIDTH = re.compile(r"[\u200b-\u200f\ufeff]")
# 行尾连字符断词：cardio-\n vascular → cardiovascular
HYPHEN_BREAK = re.compile(r"([a-z])-[ \t]*\r?\n[ \t]*([a-z])")
# 导航/模板噪声行（LibreTexts 等）。行级正则，不改标题层级。
# 章/封面/编委/练习框的结构重排走 heading_gov，不在这里做。
# 来自 wiki_reviewed 治理包、可复用的行噪声：
#   This page titled … was last modified on
#   Thumbnail:
#   1.2: Title (page N) 页脚
NAV_NOISE = re.compile(
    UI_LINE + r"|^\s*(?:This page titled .+was last modified on\b|Thumbnail:|"
    r"\d+\.\d+:\s+\S.*\(page \d+\)\s*$)",
    re.IGNORECASE,
)


# 只拆独占括号的署名。右侧要求明确句首和句末，避免把子图标签当成正文。
_CREDIT = re.compile(r"\((?:credit|attribution)\s*:\s*[^()\s][^()]*\)", re.I)
_CAPTION = re.compile(r"^(?:Fig(?:ure)?\.?|Table|Plate|Image|Source|Credit)\b", re.I)


def _split_credit(line: str) -> list[str]:
    if "(" not in line or line.count("(") != 1 or line.count(")") != 1:
        return [line]
    marker = _CREDIT.search(line)
    if not marker or not re.match(r"[A-Za-z]", line) or any(c in line for c in "|<>"):
        return [line]
    left, right = line[:marker.start()], line[marker.end():]
    if not left.endswith(" "):
        return [line]
    if right and not re.fullmatch(r" (?:The|This|These|In|When|Each|Both) \S.+[.!?]", right):
        return [line]
    prose = not _CAPTION.match(left) or FIGURE_PROSE.match(left)
    if prose and left[:-1].endswith((".", "!", "?")):
        parts = [left[:-1], marker.group()]
    else:
        parts = [line[:marker.end()]]
    if right:
        parts.append(right[1:])
    return parts


def clean_text(text: str) -> str:
    """清洗文本：去乱码 + 规范化空白 + 合并断行 + 去导航噪声。"""
    text = CONTROL_CHARS.sub("", text)          # B-1
    text = ZERO_WIDTH.sub("", text)             # B-2
    text = HYPHEN_BREAK.sub(r"\1\2", text)      # B-4（在空白规范化前）
    lines = text.split("\n")
    # B-3：每行多空格→单空格 + 去首尾空格
    lines = [re.sub(r"[ \t]+", " ", l).strip() for l in lines]
    # 去首尾空行
    while lines and not lines[0]:
        lines.pop(0)
    while lines and not lines[-1]:
        lines.pop()
    # 多空行→最多一个空行（双空行）
    out = []
    blank = 0
    for l in lines:
        overview = NUMBERED_OVERVIEW.fullmatch(l)
        if overview:
            out.extend(overview.groups())
            blank = 0
        elif NAV_NOISE.search(l):
            continue  # B-5：先识别带页码引用的摘要，再排除同形页脚。
        elif l:
            out.extend(_split_credit(l))
            blank = 0
        else:
            blank += 1
            if blank <= 1:
                out.append("")
    return "\n".join(out)


CITATION_INLINE = re.compile(
    r"[ \t]?(?:\[\s+\d{1,3}(?:\s*,\s*\d{1,3})*\s+\]|\[\d{1,3}\])"
)


def strip_inline_citations(text: str) -> str:
    """移除行内引用标记（LibreTexts `[ 1 ]` / `[2]`），保留 `[a]`、`[0,1]`、`[1.5]`。

    仅显式调用时生效（默认 clean_text 不改写方括号）；用于 HTML 逐章抓取语料，
    其参考文献已被拆为独立章节，行内标记属悬空噪声。
    """
    return CITATION_INLINE.sub("", text)


def noise_ratio(text: str) -> float:
    """噪声率：乱码字符（replacement/控制字符/私有区）占比。"""
    if not text:
        return 0.0
    bad = sum(
        1
        for ch in text
        if ch == "\ufffd"
        or (0xE000 <= ord(ch) <= 0xF8FF)
        or (ord(ch) < 0x20 and ch not in "\t\n\r")
    )
    return bad / len(text)


def main() -> None:
    argv = sys.argv[1:]
    # 复用模式：仅做行内引用标记清洗（不跑 clean_text，保持行数/空白与归并产物一致）
    if argv[:1] == ["--strip-citations-inplace"] and len(argv) >= 2:
        p = Path(argv[1])
        text = p.read_text(encoding="utf-8")
        out = strip_inline_citations(text)
        tmp = p.with_suffix(p.suffix + ".tmp")
        tmp.write_text(out, encoding="utf-8")
        os.replace(tmp, p)
        removed = text.count("[") - out.count("[")
        log.info(f"[citations] {p.name}: 移除 {removed} 处行内引用标记，字符 {len(text)} → {len(out)}")
        return
    if len(argv) < 2:
        print(__doc__)
        sys.exit(2)
    src = Path(argv[0])
    dst = Path(argv[1])
    text = src.read_text(encoding="utf-8")
    cleaned = clean_text(text)
    dst.write_text(cleaned, encoding="utf-8")
    ratio = noise_ratio(cleaned)
    log.info(f"[clean] {src.name}: {len(text)} → {len(cleaned)} 字符，噪声率 {ratio:.4f}")


if __name__ == "__main__":
    setup_logging()
    sys.exit(main())
