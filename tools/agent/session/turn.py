"""分流空桩。主路径不调用。

医疗或非医疗、以及用哪个工具，由 main_turn.run_main_turn 让模型选择。
本文件的 classify_turn 固定抛错，产品页不经过它，已整段停用。
"""

# from __future__ import annotations
#
# from typing import Any
#
# TURN_CLASSES = ("consult", "extend", "new")
#
#
# def classify_turn(
#     *,
#     user_text: str,
#     patient: dict[str, Any],
#     portrait: dict[str, Any] | None,
#     gaps: list[str],
# ) -> str:
#     """返回 consult | extend | new。主路径已不使用这三档。"""
#     raise NotImplementedError("S5：在这里写 classify_turn")
