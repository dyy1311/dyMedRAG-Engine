"""会话日志。一行一个用户动作。目录走 XDG 或 SESSION_LOG_DIR。"""
from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any


def session_log_dir() -> Path:
    """SESSION_LOG_DIR 优先，否则 ~/.local/share/medirag/sessions。"""
    raw = os.environ.get("SESSION_LOG_DIR", "").strip()
    if raw:
        return Path(raw)
    xdg = os.environ.get("XDG_DATA_HOME", "").strip()
    root = Path(xdg) if xdg else Path.home() / ".local" / "share"
    return root / "medirag" / "sessions"


def append_session_log(session_id: str, record: dict[str, Any], *, log_dir: Path | None = None) -> Path:
    """追加一行 JSON。不进 git，不进四目录。"""
    directory = log_dir or session_log_dir()
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / f"{session_id}.jsonl"
    # 旧的显式文件输出仅保留定位信息。query、host、agent、collections 可能带原文。
    line = json.dumps({"session_id": session_id, "dialog_id": int(record["dialog_id"])})
    with path.open("a", encoding="utf-8") as handle:
        handle.write(line + "\n")
    return path


def read_session_log(session_id: str, *, log_dir: Path | None = None) -> list[dict[str, Any]]:
    path = (log_dir or session_log_dir()) / f"{session_id}.jsonl"
    if not path.is_file():
        return []
    rows: list[dict[str, Any]] = []
    for line in path.read_text(encoding="utf-8").splitlines():
        if line.strip():
            rows.append(json.loads(line))
    return rows
