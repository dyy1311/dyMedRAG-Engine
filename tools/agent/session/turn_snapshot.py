"""一轮开始前的会话文件快照。强制关闭时按它退回。"""
from __future__ import annotations

from typing import Any

from tools.agent.session.errors import SessionError
from tools.agent.session.files import replace_bytes, resolve_root, session_dir
from tools.agent.session.index import restore_session_row, session_row

_OVERWRITTEN = ("session_page.json", "dialog_summary.json")
_APPENDED = ("ledger.jsonl", "chain_log.jsonl")


def capture_turn(session: dict[str, Any]) -> None:
    """覆盖文件保留原文，追加文件只记长度。None 表示开轮时不存在。"""
    folder = session_dir(session)
    if folder is None:
        raise SessionError("没有这份会话")
    snap: dict[str, Any] = {"row": session_row(session)}
    for name in _OVERWRITTEN:
        path = folder / name
        snap[name] = path.read_bytes() if path.is_file() else None
    for name in _APPENDED:
        path = folder / name
        snap[name] = path.stat().st_size if path.is_file() else None
    session["turn_snapshot"] = snap


def restore_turn(session: dict[str, Any]) -> None:
    """把四份会话文件及自己的索引行退回开轮快照。不改健康档案。"""
    folder = session_dir(session)
    snap = session.get("turn_snapshot")
    if folder is None or not isinstance(snap, dict):
        raise SessionError("没有开轮快照")
    row = snap.get("row")
    if not isinstance(row, dict) or row.get("session_id") != session["session_id"]:
        raise SessionError("会话索引对不上")
    for name in _OVERWRITTEN:
        if name not in snap or not isinstance(snap[name], (bytes, type(None))):
            raise SessionError("没有开轮快照")
    for name in _APPENDED:
        path = folder / name
        length = snap.get(name, -1)
        if length is None:
            continue
        if type(length) is not int or length < 0 or not path.is_file() or path.stat().st_size < length:
            raise SessionError(f"{name} 无法退回开轮长度")

    for name in _OVERWRITTEN + _APPENDED:
        path = folder / name
        if snap[name] is None:
            path.unlink(missing_ok=True)
        elif name in _OVERWRITTEN:
            replace_bytes(path, snap[name])
        else:
            with path.open("r+b") as handle:
                handle.truncate(snap[name])
    restore_session_row(session, row)
    from tools.agent.health.archive import discard_feedback

    discard_feedback(session["user_id"], session["session_id"], data_root=resolve_root(session))
    session.pop("turn_snapshot")
    from tools.agent.session.diagnostics import note_rollback
    note_rollback(session, snap.get("turn_id"))


def idle_exit(session: dict[str, Any]) -> None:
    """空闲退出不回退文件。"""
    del session


def force_close(session: dict[str, Any]) -> None:
    """确认强制关闭之后：升旗、丢掉未确认变更、退回四份会话文件。"""
    from tools.runtime.cancel import mark_closing

    mark_closing()
    rollback_open_turn(session)


def rollback_open_turn(session: dict[str, Any]) -> None:
    """准备中断时可能还没有快照，已完成的上一轮不能回退。"""
    from tools.agent.change_chain.host import drop_confirm

    if "turn_snapshot" in session:
        restore_turn(session)
    drop_confirm(session)
    session["archive_status"] = "none"


def assert_accepting() -> None:
    """关闭旗升起后不再开始新的一轮。"""
    from tools.runtime.cancel import closing

    if closing():
        raise SessionError("进程已关闭")
