"""子图入参空桩。主路径不调用。

开链直接调用 thought_chain.loop.run_thought_chain，不经 subgraph_inputs。
该函数固定抛错，已整段停用。
"""

# from __future__ import annotations
#
# from typing import Any
#
#
# def subgraph_inputs(
#     *,
#     mode: str,
#     query: str,
#     prior_query: str,
#     patient: dict[str, Any],
#     portrait: dict[str, Any] | None,
#     opening_recall: dict[str, list[dict[str, Any]]],
#     appended_recall: dict[str, list[dict[str, Any]]],
# ) -> dict[str, Any]:
#     """旧入参只接受 full | rethink。现行开链用 prompt_kind，不走这个函数。"""
#     raise NotImplementedError("S5：在这里组装子图入参")
