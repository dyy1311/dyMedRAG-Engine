"""一个用户名下的会话索引。列表只认这份文件，不扫描会话目录。"""
from __future__ import annotations

import json
import shutil
from datetime import datetime
from pathlib import Path
from typing import Any

from tools.agent.clock import strip_stamp, zoned_stamp
from tools.agent.session.errors import SessionError
from tools.agent.session.files import iter_session_rows, replace_bytes, resolve_root
from tools.agent.session.kit import store_data_dir

_EMPTY_TITLE = "空会话"
_TITLE_CHARS = 32
_INDEX_ERROR = "会话索引对不上"


def index_path(user_id: str, data_root: Path | None = None) -> Path:
    root = data_root or store_data_dir()
    return Path(root) / "users" / str(user_id) / "session_index.json"


def _stamp() -> str:
    return zoned_stamp()


def _title_from_query(text: str) -> str:
    compact = " ".join(str(text or "").split())
    if not compact:
        return _EMPTY_TITLE
    return compact[:_TITLE_CHARS]


def _ledger_title(folder: Path) -> str:
    for item in iter_session_rows(folder / "ledger.jsonl"):
        if item.get("type") == "user_query":
            body = item.get("body") if isinstance(item.get("body"), dict) else {}
            return _title_from_query(strip_stamp(str(body.get("text") or "")))
    return _EMPTY_TITLE


def _build_index(user_id: str, data_root: Path | None) -> dict[str, Any]:
    """索引文件还不存在时，用已有会话目录建立一次。之后不再扫描。"""
    root = data_root or store_data_dir()
    sessions_dir = Path(root) / "users" / str(user_id) / "sessions"
    found: list[tuple[float, str, str]] = []
    if sessions_dir.is_dir():
        for folder in sessions_dir.iterdir():
            page = folder / "session_page.json"
            if not folder.is_dir() or not page.is_file():
                continue
            found.append((page.stat().st_mtime, folder.name, _ledger_title(folder)))
    found.sort(key=lambda item: (item[0], item[1]))
    rows = [
        {
            "session_id": session_id,
            "title": title,
            "updated_at": datetime.fromtimestamp(mtime).astimezone().isoformat(timespec="seconds"),
        }
        for mtime, session_id, title in found
    ]
    index = {
        "active_session_id": rows[-1]["session_id"] if rows else "",
        "sessions": rows,
    }
    _write_index(user_id, index, data_root)
    return index


def read_index(user_id: str, *, data_root: Path | None = None) -> dict[str, Any]:
    """没有文件时先按已有目录建立。文件在但字段对不上，直接报错。"""
    path = index_path(user_id, data_root)
    if not path.is_file():
        return _build_index(user_id, data_root)
    try:
        loaded = json.loads(path.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, UnicodeDecodeError) as exc:
        raise SessionError(_INDEX_ERROR) from exc
    if not isinstance(loaded, dict):
        raise SessionError(_INDEX_ERROR)
    active = loaded.get("active_session_id")
    rows = loaded.get("sessions")
    if not isinstance(active, str) or not isinstance(rows, list):
        raise SessionError(_INDEX_ERROR)
    seen: set[str] = set()
    for row in rows:
        if not isinstance(row, dict):
            raise SessionError(_INDEX_ERROR)
        session_id = row.get("session_id")
        title = row.get("title")
        updated_at = row.get("updated_at")
        if not isinstance(session_id, str) or not session_id:
            raise SessionError(_INDEX_ERROR)
        if not isinstance(title, str) or not title:
            raise SessionError(_INDEX_ERROR)
        if not isinstance(updated_at, str) or not updated_at:
            raise SessionError(_INDEX_ERROR)
        if session_id in seen:
            raise SessionError(_INDEX_ERROR)
        seen.add(session_id)
    if active and active not in seen:
        raise SessionError(_INDEX_ERROR)
    return {"active_session_id": active, "sessions": rows}


def _write_index(user_id: str, index: dict[str, Any], data_root: Path | None) -> None:
    path = index_path(user_id, data_root)
    path.parent.mkdir(parents=True, exist_ok=True)
    replace_bytes(path, json.dumps(index, ensure_ascii=False).encode("utf-8"))


def session_row(session: dict[str, Any]) -> dict[str, str]:
    """取开轮时的索引行，不保存其他会话和活动选择。"""
    index = read_index(session["user_id"], data_root=resolve_root(session))
    for row in index["sessions"]:
        if row["session_id"] == session["session_id"]:
            return row
    raise SessionError(_INDEX_ERROR)


def restore_session_row(session: dict[str, Any], saved: dict[str, str]) -> None:
    """合并到最新索引，保留其他会话的修改和当前选择。"""
    root = resolve_root(session)
    user_id = session["user_id"]
    index = read_index(user_id, data_root=root)
    for row in index["sessions"]:
        if row["session_id"] == session["session_id"]:
            row.update(saved)
            _write_index(user_id, index, root)
            return
    raise SessionError(_INDEX_ERROR)


def list_sessions(user_id: str, *, data_root: Path | None = None) -> list[dict[str, Any]]:
    index = read_index(user_id, data_root=data_root)
    active = index["active_session_id"]
    return [
        {
            "session_id": row["session_id"],
            "title": row["title"],
            "updated_at": row["updated_at"],
            "active": row["session_id"] == active,
        }
        for row in index["sessions"]
    ]


def active_session_id(user_id: str, *, data_root: Path | None = None) -> str:
    return str(read_index(user_id, data_root=data_root)["active_session_id"])


def latest_session_id(user_id: str, *, data_root: Path | None = None) -> str:
    """有会话时返回更新时间最晚的一份。一份都没有则返回空字符串。"""
    rows = read_index(user_id, data_root=data_root)["sessions"]
    if not rows:
        return ""
    newest = max(rows, key=lambda row: str(row.get("updated_at") or ""))
    return str(newest["session_id"])


def register_session(session: dict[str, Any]) -> None:
    """新建或再次打开时写入索引，并把这一份标成当前。不改其它会话的账本。"""
    user_id = str(session.get("user_id") or "")
    if not user_id:
        return
    root = resolve_root(session)
    index = read_index(user_id, data_root=root)
    session_id = str(session["session_id"])
    now = _stamp()
    found = False
    for row in index["sessions"]:
        if row["session_id"] == session_id:
            row["updated_at"] = now
            found = True
            break
    if not found:
        index["sessions"].append({
            "session_id": session_id,
            "title": _EMPTY_TITLE,
            "updated_at": now,
        })
    index["active_session_id"] = session_id
    _write_index(user_id, index, root)


def note_ledger(session: dict[str, Any], event: dict[str, Any]) -> None:
    """账本追加后刷新索引。标题只在还是空会话时，取第一句原话。"""
    user_id = str(session.get("user_id") or "")
    if not user_id:
        return
    root = resolve_root(session)
    index = read_index(user_id, data_root=root)
    session_id = str(session.get("session_id") or "")
    now = _stamp()
    for row in index["sessions"]:
        if row["session_id"] != session_id:
            continue
        row["updated_at"] = now
        if row["title"] == _EMPTY_TITLE and event.get("type") == "user_query":
            body = event.get("body") if isinstance(event.get("body"), dict) else {}
            row["title"] = _title_from_query(strip_stamp(str(body.get("text") or "")))
        _write_index(user_id, index, root)
        return


def _session_folder(user_id: str, session_id: str, data_root: Path | None) -> Path:
    """只允许这个用户 sessions 目录下的一层名字。"""
    if not session_id or session_id in {".", ".."} or "/" in session_id or "\\" in session_id:
        raise SessionError("没有这份会话")
    root = (data_root or store_data_dir()).resolve()
    base = (root / "users" / str(user_id) / "sessions").resolve()
    folder = (base / session_id).resolve()
    if folder.parent != base:
        raise SessionError("没有这份会话")
    return folder


def remove_session(user_id: str, session_id: str, *, data_root: Path | None = None) -> str:
    """从索引去掉一份，并删掉它的目录。返回还该打开的会话；一份不剩则返回空字符串。"""
    chosen = str(session_id or "")
    folder = _session_folder(user_id, chosen, data_root)
    index = read_index(user_id, data_root=data_root)
    rows = list(index["sessions"])
    position = next((i for i, row in enumerate(rows) if row["session_id"] == chosen), None)
    if position is None:
        raise SessionError("没有这份会话")
    from tools.agent.session.diagnostics import clear_session
    from tools.agent.health.archive import discard_feedback

    clear_session(data_root or store_data_dir(), user_id, chosen)
    discard_feedback(user_id, chosen, data_root=data_root or store_data_dir())
    rows.pop(position)
    if not rows:
        nxt = ""
    elif index["active_session_id"] == chosen:
        nxt = rows[min(position, len(rows) - 1)]["session_id"]
    else:
        nxt = str(index["active_session_id"])
    index["sessions"] = rows
    index["active_session_id"] = nxt
    _write_index(user_id, index, data_root)
    if folder.is_dir():
        shutil.rmtree(folder)
    return nxt


def activate_session(user_id: str, session_id: str, *, data_root: Path | None = None) -> None:
    """加载一份已经在索引里的会话，标成当前。"""
    index = read_index(user_id, data_root=data_root)
    now = _stamp()
    for row in index["sessions"]:
        if row["session_id"] != str(session_id):
            continue
        row["updated_at"] = now
        index["active_session_id"] = str(session_id)
        _write_index(user_id, index, data_root)
        return
    raise SessionError("没有这份会话")
