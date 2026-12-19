"""旧的投影函数。用户看见的句子不从这里出去。

安全出口在 exit.apply_exit：空正文、确诊和开药字样在那里拒绝。
它只把 final_summary 原样返回，不追加采用声明，也不扫禁句。
"""
from __future__ import annotations

from pathlib import Path
from typing import Any

from tools.agent.thought_chain.prompt import slot_text

AUDIENCES = ("public", "professional")


def audience_of(user_id: str, *, repo: Path | None = None) -> str:
    """受众跟 user_id。虚拟用户写在 demos 档案的 audience 上，缺省为 public。"""
    import yaml

    root = repo or Path(__file__).resolve().parents[3]
    folder = root / "demos"
    if not folder.is_dir():
        return "public"
    for path in sorted(folder.glob("*.yaml")):
        data = yaml.safe_load(path.read_text(encoding="utf-8"))
        if not isinstance(data, dict) or str(data.get("id") or "") != str(user_id):
            continue
        audience = str(data.get("audience") or "public")
        if audience not in AUDIENCES:
            raise ValueError("audience 只接受 public|professional")
        return audience
    return "public"


def project_answer(
    *,
    audience: str,
    final_summary: str,
    portrait: dict[str, Any],
    portrait_intent: str | None = None,
    answer_lang: str = "zh",
) -> str:
    """只返回总结原文。portrait_intent 与 answer_lang 不参与这句。

    采用声明、急症首行和文末参考句不在这里加。那些在 exit.apply_exit。
    """
    if audience not in AUDIENCES:
        raise ValueError("audience 只接受 public|professional")
    del portrait_intent, answer_lang
    text = str(final_summary or "").strip()
    if not text:
        text = slot_text(portrait or {}, "summary.final_summary")
    return text
