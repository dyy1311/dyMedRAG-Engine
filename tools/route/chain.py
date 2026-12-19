"""医学侧画像空模板。填槽后置 Agent。思考引导不在本对象。"""
from __future__ import annotations

from pathlib import Path
from typing import Any

import yaml

_ROOT = Path(__file__).resolve().parents[2]


def empty_chain(*, agent: dict[str, Any] | None = None) -> dict:
    """按 agent_config.portrait.groups 实例化，值全为 None。

    gaps 为 dotted 名（如 mechanism.symptoms），避免组间撞名。
    机制段第一步是 symptoms，不是 disease；疾病原理在 summary.disease_principle。
    """
    if agent is None:
        agent = yaml.safe_load((_ROOT / "agent_config.yaml").read_text(encoding="utf-8"))
    groups = agent["portrait"]["groups"]
    out: dict[str, Any] = {}
    gaps: list[str] = []
    for group_name, keys in groups.items():
        slot_map = {str(k): None for k in keys}
        out[str(group_name)] = slot_map
        gaps.extend(f"{group_name}.{k}" for k in slot_map)
    out["gaps"] = gaps
    return out
