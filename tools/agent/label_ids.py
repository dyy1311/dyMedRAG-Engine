"""核对模型正文抄录的说明书编号。只做标识符比对。"""
import re

# 显式声明允许各段长度变化。独立编号只认接近 UUID 的形状，每段可多抄或漏抄一位。
_DECLARED_SET_ID = re.compile(
    r"""(?<![a-z0-9_])(?:L2-SPL-|set_id["'`]?(?:\s*(?:[:：=为是]|is\b)\s*|\s+))["'`]?"""
    r"([a-f0-9]+(?:-[a-f0-9]+){4})(?![a-z0-9_-])",
    re.ASCII | re.IGNORECASE,
)
_BARE_ID = re.compile(
    r"(?<![a-z0-9_-])[a-f0-9]{7,9}(?:-[a-f0-9]{3,5}){3}-[a-f0-9]{11,13}(?![a-z0-9_-])",
    re.ASCII | re.IGNORECASE,
)


def label_ids_in_text(text: str, *, bare: bool) -> set[str]:
    ids = {value.lower() for value in _DECLARED_SET_ID.findall(text)}
    if bare:
        ids.update(value.lower() for value in _BARE_ID.findall(text))
    return ids


def has_uuid_id(ids: set[str]) -> bool:
    return any(_BARE_ID.fullmatch(value) for value in ids)
