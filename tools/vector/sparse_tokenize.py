"""稀疏分词：jieba + 用户词典 → 空格拼接。

索引侧（灌库）与查询侧（P1-4）共用同一实现，保证分词一致、可复算。
原词灌入：不去标签、不做入库侧 stopword（HTML 标签噪声靠查询侧 stopword 过滤）。
"""
from __future__ import annotations

from pathlib import Path

import jieba

ROOT = Path(__file__).resolve().parents[2]

# 默认用户词典（领域补丁，不是中文词表本体）
DEFAULT_USERDICT = ROOT / "vector" / "lexicon" / "v1.txt"

# 已加载的 userdict 路径（按路径去重，避免重复 load_userdict 累积全局词典）
_loaded: set[Path] = set()


def _ensure_userdict(userdict: Path | None) -> None:
    # resolve 后按规范路径去重，避免相对/绝对路径各 load 一次把词表叠进去
    path = (userdict or DEFAULT_USERDICT).resolve()
    if path in _loaded:
        return
    if not path.is_file():
        raise FileNotFoundError(f"jieba 用户词典不存在: {path}")
    jieba.load_userdict(str(path))
    _loaded.add(path)


def tokenize(text: str, userdict: Path | None = None) -> str:
    """jieba.cut 精确模式 → 过滤空白 token → 空格拼接。空文本返回空串。"""
    if not text:
        return ""
    _ensure_userdict(userdict)
    return " ".join(t for t in jieba.cut(text) if t.strip())
