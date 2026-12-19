"""会话窗口。停问词仍可识别，但不再因此自动执行。"""
from __future__ import annotations

from typing import Any

from tools.agent.thought_chain.prompt import NO_MORE_TOKENS


def is_no_more_text(user_text: str) -> bool:
    """用户不再补充。复用思考链停问词，空串不是停问。"""
    blob = str(user_text or "").strip()
    if not blob:
        return False
    done = {token.lower() for token in NO_MORE_TOKENS}
    return blob.lower() in done


def append_pending(
    pending: list[str] | None,
    user_text: str,
) -> dict[str, Any]:
    """把本句追加进缓冲。停问词关闭窗口且不入列。"""
    pending_out = list(pending or [])
    text = str(user_text or "").strip()
    if is_no_more_text(text):
        return {
            "pending": pending_out,
            "closed": True,
            "reason": "no_more",
            "text": text,
        }
    pending_out.append(text)
    return {
        "pending": pending_out,
        "closed": False,
        "reason": "",
        "text": text,
    }


def format_pending_query(pending: list[str] | None) -> str:
    """窗口内补充按序号拼给画像链。单句由调用方直接用原文。"""
    rows = [str(item).strip() for item in (pending or []) if str(item).strip()]
    if not rows:
        return "（无）"
    return "\n".join(f"{index}. {item}" for index, item in enumerate(rows, 1))
