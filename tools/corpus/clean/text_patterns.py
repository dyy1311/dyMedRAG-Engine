"""正文清洗与分块共用的行结构。表达式仅用于区分结构，不判主题。"""
import re

# 词语本身可被正文、表格或例子引用。只删除独占一行的界面标签。
UI_LINE = (
    r"^\s*(?:(?:Was this article helpful\??|Recommended articles|Last updated|"
    r"Save as PDF|Page ID|Article type|Show TOC|Back to top)|"
    r"Page ID\s*:?\s*\d+|Last updated\s*:?\s*\d{4}-\d{2}-\d{2})\s*$"
)

# 只在编号小节的标题之后切开明确的页面摘要，保留两边的文本。
NUMBERED_OVERVIEW = re.compile(
    r"^(\d{1,2}\.\d{1,2}:\s+\S.{0,120}?)\s+"
    r"(This (?:page|section) (?:covers|details|explains|discusses|describes|summarizes)\s+\S.*)$"
)

FIGURE_PROSE = re.compile(
    r"^Figure\s*\d+(?:\.\d+)*\s+(?:shows|illustrates|compares|depicts|demonstrates)\b", re.I)

_TERM = re.compile(r"[A-Z][a-zA-Z'-]*(?: [a-zA-Z'-]+){0,5}")
_UI = re.compile(UI_LINE, re.I)


def parallel_terms(first: str, second: str, third: str) -> bool:
    """三个空行分隔的英文短语可能同属一个列表，仍需模型区分模板与正文。"""
    return all(6 <= len(s) <= 70 and _TERM.fullmatch(s) and not _UI.fullmatch(s)
               for s in (first, second, third))


def in_parallel_terms(lines: list[str], index: int) -> bool:
    """行号从零开始，只看以该行作首、中、末项的三项组合。"""
    for start in (index - 4, index - 2, index):
        if (0 <= start and start + 4 < len(lines)
                and not lines[start + 1].strip() and not lines[start + 3].strip()
                and parallel_terms(*(lines[i].strip() for i in (start, start + 2, start + 4)))):
            return True
    return False
