"""会话四份文件。没有 user_id 不建目录。"""
from __future__ import annotations

import json
import os
import tempfile
from pathlib import Path
from typing import Any, Iterator

from tools.agent.clock import strip_stamp
from tools.agent.session.errors import SessionError
from tools.agent.session.kit import store_data_dir

_MISSING = "没有这份会话"


def resolve_root(session: dict[str, Any]) -> Path:
    raw = str(session.get("data_root") or "")
    if raw:
        return Path(raw)
    return store_data_dir()


def session_dir(session: dict[str, Any]) -> Path | None:
    """有 user_id 才返回目录。"""
    user_id = str(session.get("user_id") or "")
    if not user_id:
        return None
    return resolve_root(session) / "users" / user_id / "sessions" / str(session["session_id"])


def replace_bytes(path: Path, data: bytes) -> None:
    """先在同一目录完整写出，替换失败时保留旧文件。"""
    fd, temp = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=path.parent)
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(data)
        os.replace(temp, path)
    finally:
        Path(temp).unlink(missing_ok=True)


def ensure_session_files(session: dict[str, Any]) -> None:
    folder = session_dir(session)
    if folder is None:
        return
    folder.mkdir(parents=True, exist_ok=True)
    for name in ("ledger.jsonl", "chain_log.jsonl"):
        path = folder / name
        if not path.exists():
            path.write_text("", encoding="utf-8")
    if not (folder / "session_page.json").exists():
        write_page(session)
    if not (folder / "dialog_summary.json").exists():
        write_summary(session)
    from tools.agent.session.index import register_session

    register_session(session)


def append_jsonl(session: dict[str, Any], name: str, event: dict[str, Any]) -> None:
    folder = session_dir(session)
    if folder is None:
        return
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / name
    row = (json.dumps(event, ensure_ascii=False) + "\n").encode("utf-8")
    with path.open("a+b") as handle:
        # 旧文件最后一条可能没有行尾。只在追加时补分隔，使强退能按原字节数还原。
        if handle.seek(0, os.SEEK_END):
            handle.seek(-1, os.SEEK_END)
            if handle.read(1) != b"\n":
                row = b"\n" + row
        handle.write(row)
    if name == "ledger.jsonl":
        from tools.agent.session.index import note_ledger

        note_ledger(session, event)


def write_page(session: dict[str, Any]) -> None:
    folder = session_dir(session)
    if folder is None:
        return
    folder.mkdir(parents=True, exist_ok=True)
    idle = session.get("archive_change_idle")
    if isinstance(idle, bool) or not isinstance(idle, int) or idle < 0:
        raise SessionError("session_page 缺 archive_change_idle")
    payload: dict[str, Any] = {
        "portrait": session.get("slots") or {},
        "recall": session.get("recall") or [],
        "hint_collections": list(session.get("hint_collections") or []),
        "archive_change_idle": idle,
    }
    replace_bytes(folder / "session_page.json", json.dumps(payload, ensure_ascii=False).encode("utf-8"))


def write_summary(session: dict[str, Any], *, summary: dict[str, Any] | None = None) -> None:
    """正文与游标一起提交。有用户时先原子替换文件，成功后才推进内存。"""
    folder = session_dir(session)
    stored = summary if summary is not None else session.get("dialog_summary") or {}
    payload = {
        "text": str(stored.get("text") or ""),
        "through_dialog_id": int(stored.get("through_dialog_id") or 0),
    }
    if folder is not None:
        folder.mkdir(parents=True, exist_ok=True)
        replace_bytes(folder / "dialog_summary.json", json.dumps(payload, ensure_ascii=False).encode("utf-8"))
    session["dialog_summary"] = payload


def iter_session_rows(path: Path) -> Iterator[dict[str, Any]]:
    """按文件行读取。正文中的 U+2028 等字符不能作为 JSONL 记录边界。"""
    if not path.is_file():
        return
    with path.open(encoding="utf-8") as handle:
        for line in handle:
            if not line.strip():
                continue
            item = json.loads(line)
            if isinstance(item, dict):
                yield item


def _queries_from_ledger(ledger: list[dict[str, Any]]) -> tuple[list[dict[str, Any]], int]:
    """原句不在四份文件的单独字段里，从总表的 user_query 按出现顺序还原。"""
    order: list[int] = []
    texts: dict[int, str] = {}
    for item in ledger:
        if item.get("type") != "user_query":
            continue
        dialog_id = int(item.get("dialog_id") or 0)
        if dialog_id < 1:
            continue
        if dialog_id not in texts:
            order.append(dialog_id)
        body = item.get("body") if isinstance(item.get("body"), dict) else {}
        texts[dialog_id] = strip_stamp(str(body.get("text") or ""))
    queries = [{"dialog_id": dialog_id, "text": texts[dialog_id]} for dialog_id in order]
    next_dialog = max(order) + 1 if order else 1
    return queries, next_dialog


def load_session(
    user_id: str,
    session_id: str,
    *,
    data_root: Path | None = None,
) -> dict[str, Any]:
    """按用户和会话读回。对不上或没有目录，都是同一种错误。"""
    root = data_root or store_data_dir()
    folder = root / "users" / str(user_id) / "sessions" / str(session_id)
    if not folder.is_dir():
        raise SessionError(_MISSING)
    page_path = folder / "session_page.json"
    if not page_path.is_file():
        raise SessionError(_MISSING)
    page = json.loads(page_path.read_text(encoding="utf-8"))
    if "patient_live" in page or "patient_snapshot" in page:
        raise SessionError("session_page 不能保存 patient_live 或 patient_snapshot")
    idle = page.get("archive_change_idle")
    if isinstance(idle, bool) or not isinstance(idle, int) or idle < 0:
        raise SessionError("session_page 缺 archive_change_idle")
    slots = page.get("portrait") or {}
    if isinstance(slots, dict):
        for slot in slots.values():
            previous = slot.get("previous") if isinstance(slot, dict) else None
            if isinstance(previous, dict):
                slot["previous"] = {int(key): value for key, value in previous.items()}
    summary = {"text": "", "through_dialog_id": 0}
    summary_path = folder / "dialog_summary.json"
    if summary_path.is_file():
        loaded = json.loads(summary_path.read_text(encoding="utf-8"))
        if isinstance(loaded, dict):
            summary = loaded
    ledger = list(iter_session_rows(folder / "ledger.jsonl"))
    chain = list(iter_session_rows(folder / "chain_log.jsonl"))
    next_seq = 1 + max((int(item.get("seq") or 0) for item in ledger), default=0)
    next_chain = 1 + max((int(item.get("seq") or 0) for item in chain), default=0)
    queries, next_dialog = _queries_from_ledger(ledger)
    from tools.agent.session.index import activate_session

    activate_session(str(user_id), str(session_id), data_root=root)
    session = {
        "user_id": str(user_id),
        "session_id": str(session_id),
        "data_root": str(root),
        "next_dialog": next_dialog,
        "next_seq": next_seq,
        "next_chain_seq": next_chain,
        "queries": queries,
        "pending_replies": [],
        "slots": page.get("portrait") or {},
        "recall": page.get("recall") or [],
        "opening_recall": {},
        "appended_recall": {},
        "hint_collections": list(page.get("hint_collections") or []),
        "archive_change_idle": idle,
        "dialog_summary": summary,
        "ledger": ledger,
        "chain_log": chain,
    }
    live = _memory_health(str(user_id), root)
    if live is not None:
        session["patient_live"] = live
    from tools.agent.change_chain.host import restore_pending_turn

    restore_pending_turn(session)
    return session


def _memory_health(user_id: str, root: Path) -> dict[str, Any] | None:
    """已知用户的固定档案解密进内存。空档案不占 patient_live。页面文件不写这份明文。"""
    from tools.agent.health.archive import ArchiveError, archive_has_text, audience_for, open_archive

    try:
        audience_for(user_id, root)
    except ArchiveError:
        return None
    plain = open_archive(user_id, data_root=root)
    if not archive_has_text(plain):
        return None
    return plain
