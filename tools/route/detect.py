"""从 query 抽疾病谱与 L1 hit 学科。注入优先，见 probe。"""
from __future__ import annotations

from typing import Any

from tools.corpus.label.disease_matching import DISEASE_ORDER, load_disease_terms
from tools.retrieval.query import RetrievalConfigError
from tools.retrieval.terms import align_query


def _is_substr(text: str, term: str) -> bool:
    if not text or not term:
        return False
    if term.casefold() in text.casefold():
        return True
    return term in text


def detect_hit_subjects(query: str, aliases: dict[str, list[str]]) -> list[str]:
    """按别名最长子串命中 subject；短别名被更长命中覆盖。"""
    pairs: list[tuple[str, str]] = []
    for subject, words in aliases.items():
        for word in words:
            w = str(word)
            if _is_substr(query, w):
                pairs.append((str(subject), w))
    kept_subjects: list[str] = []
    seen: set[str] = set()
    for subject, word in pairs:
        if any(len(other) > len(word) and word.casefold() in other.casefold()
               for _, other in pairs):
            continue
        if subject not in seen:
            kept_subjects.append(subject)
            seen.add(subject)
    return kept_subjects


def disease_terms_for_query() -> dict[str, dict]:
    """查询侧将 MeSH 文件不可读归入检索依赖故障。"""
    try:
        return load_disease_terms()
    except OSError as exc:
        raise RetrievalConfigError("无法读取 MeSH 词表") from exc


def detect_disease_keys(query: str, aliases: dict[str, list[str]], *, use_mesh: bool = True) -> list[str]:
    """谱键：MeSH all_terms 子串 ∪ route_disease_aliases 子串，保 DISEASE_ORDER。"""
    table = disease_terms_for_query() if use_mesh else {}
    out: list[str] = []
    for key in DISEASE_ORDER:
        words = list(table.get(key, {}).get("all_terms") or [])
        words.extend(str(w) for w in (aliases.get(key) or []))
        if any(_is_substr(query, str(w)) for w in words):
            out.append(key)
    return out


def detect_disease_keys_aligned(
    query: str,
    aliases: dict[str, list[str]],
    gloss: Any,
) -> list[str]:
    """先 N2 再抽谱，与 route.probe / 思考链开场同一口径。"""
    # 已装词表在加载时必须有中英对照。未装时仅使用配置别名。
    return detect_disease_keys(align_query(query, gloss), aliases, use_mesh=bool(gloss.primary or gloss.open))
