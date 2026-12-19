"""查询侧：与灌库同一 tokenize，丢停用词与纯标点，构造 FTS5 MATCH。"""
from __future__ import annotations

from pathlib import Path

from tools.vector.sparse_tokenize import tokenize


class RetrievalConfigError(ValueError):
    """stopword 文件缺失或空。CLI 映射退出码 2。"""


class QueryError(ValueError):
    """查询滤空或 MATCH 无法构造。CLI 映射退出码 1。"""


def load_stopwords(path: Path) -> frozenset[str]:
    """UTF-8 一行一词；# 注释与空行忽略。匹配用 casefold。文件不存在或无词 → 错。"""
    if not path.is_file():
        raise RetrievalConfigError(f"stopword 文件不存在: {path}")
    terms: list[str] = []
    for line in path.read_text(encoding="utf-8").splitlines():
        s = line.strip()
        if not s or s.startswith("#"):
            continue
        terms.append(s.casefold())
    if not terms:
        raise RetrievalConfigError(f"stopword 文件为空: {path}")
    return frozenset(terms)


def is_pure_punct(token: str) -> bool:
    """不含任何字母/数字（含希腊字母等 Unicode 字母）则视为纯标点。"""
    return not any(ch.isalnum() for ch in token)


def query_tokens(text: str, stopwords: set[str], userdict: Path | None = None) -> list[str]:
    """tokenize 后丢纯标点与停用词。stopwords 须已 casefold。"""
    folded = stopwords
    out: list[str] = []
    for tok in tokenize(text, userdict=userdict).split():
        if is_pure_punct(tok):
            continue
        if tok.casefold() in folded:
            continue
        out.append(tok)
    return out


def match_expr(tokens: list[str]) -> str:
    """每个 token 加双引号后 OR 连接。

    FTS5 MATCH 先做布尔过滤再 bm25。AND 要求查询词全在文档里，长问句会零候选。
    OR 任一内容词即可入围，排序仍靠 bm25（IDF 压常用词）。AND/OR/NOT 当字面词时已被引号保护。
    """
    if not tokens:
        raise QueryError("查询滤空")
    parts = []
    for tok in tokens:
        parts.append('"' + tok.replace('"', '""') + '"')
    return " OR ".join(parts)


def overlap_count(tokens: list[str], content: str) -> int:
    """content 是 FTS5 已分词串。计有多少查询 token 作为整词出现。"""
    bag = set(content.casefold().split())
    return sum(1 for t in tokens if t.casefold() in bag)


def overlap_need(n_tokens: int, min_should_match: int) -> int:
    """查询不足 min_should_match 个内容词时，门槛降为「全中」。"""
    if min_should_match < 1:
        raise QueryError("min_should_match 必须 >= 1")
    if n_tokens < 1:
        raise QueryError("查询滤空")
    return min(min_should_match, n_tokens)


def prepare_query(text: str, stopwords: set[str], userdict: Path | None = None) -> str:
    """query → MATCH 串。滤空则 QueryError，不搜全库。"""
    return match_expr(query_tokens(text, stopwords, userdict=userdict))
