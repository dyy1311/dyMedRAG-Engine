"""一轮编排空桩。主路径不调用。

现行一轮是 main_turn.run_main_turn，然后 cache_query 或 execute。
本文件的 run_turn 固定抛 SessionError，已整段停用。
填链探针 tools.agent.thought_chain 也不走这里。
"""

# from __future__ import annotations
#
# from tools.agent.session.errors import SessionError
#
#
# def run_turn(
#     *,
#     user_id: str,
#     session_id: str,
#     user_text: str,
#     audience: str,
# ) -> str:
#     """旧次序：读两张 SQLite、classify_turn、再投影。这些都不是现行入口。"""
#     del user_id, session_id, user_text, audience
#     raise SessionError("S5：run_turn 的次序见本函数文档，业务在 turn/store/project 里填")
