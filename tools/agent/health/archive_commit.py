"""在同一用户锁内提交 health.json 和 health_log.jsonl。

.health.pending 落盘后才能动目标文件。它存在即表示尚未提交，恢复可重复执行。
普通追加只备份旧日志长度。导入覆盖整份日志，需备份旧日志密文。
"""
from __future__ import annotations

import base64
import hashlib
import json
import os
from contextlib import contextmanager
from pathlib import Path
from typing import Iterator

_PENDING = ".health.pending"


def feedback_path(folder: Path, session_id: str) -> Path:
    """只用会话名的摘要定位临时密文，不把路径或会话原名放进回滚标记。"""
    return folder / (".health.feedback-" + hashlib.sha256(session_id.encode()).hexdigest())


class ArchiveError(Exception):
    """档案读写或校验失败。"""


class ArchiveCommittedError(ArchiveError):
    """两份文件都已写完，不能再按未提交重试。"""


def _sync_dir(folder: Path) -> None:
    fd = os.open(folder, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def replace_bytes(path: Path, data: bytes) -> None:
    """同目录写完临时文件、同步后原子替换。调用方持有用户锁。"""
    temp = path.with_name(f".{path.name}.tmp")
    try:
        with temp.open("wb") as stream:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temp, path)
        _sync_dir(path.parent)
    finally:
        temp.unlink(missing_ok=True)


def _backup(path: Path) -> str | None:
    return base64.b64encode(path.read_bytes()).decode("ascii") if path.exists() else None


def _restore(path: Path, content: str | None) -> None:
    if content is None:
        path.unlink(missing_ok=True)
    else:
        replace_bytes(path, base64.b64decode(content, validate=True))


def recover(folder: Path) -> None:
    pending = folder / _PENDING
    if not pending.exists():
        return
    try:
        saved = json.loads(pending.read_bytes())
        if saved["phase"] != "prepared":
            raise ValueError("无法识别提交阶段")
        log = folder / "health_log.jsonl"
        if "log_size" in saved:
            size = saved["log_size"]
            if type(size) is not int or not 0 <= size <= log.stat().st_size:
                raise ValueError("日志长度不符")
            with log.open("r+b") as stream:
                stream.truncate(size)
                os.fsync(stream.fileno())
        else:
            _restore(log, saved["log"])
        _restore(folder / "health.json", saved["health"])
        if "feedback" in saved:
            name = saved["feedback"]
            if not name.startswith(".health.feedback-") or Path(name).name != name:
                raise ValueError("补记文件名无效")
            (folder / name).unlink(missing_ok=True)
        _sync_dir(folder)
        pending.unlink()
        _sync_dir(folder)
    except Exception as exc:
        raise ArchiveError("档案恢复未完成，请先检查本机文件") from exc


@contextmanager
def transaction(folder: Path, *, replace_log: bool = False, feedback_session: str = "") -> Iterator[None]:
    """删除回滚记录即提交。新凭据只能随本次写入创建，不得覆盖未补记的操作。"""
    folder.mkdir(parents=True, exist_ok=True)
    pending = folder / _PENDING
    log = folder / "health_log.jsonl"
    saved = {"phase": "prepared", "health": _backup(folder / "health.json")}
    if feedback_session:
        receipt = feedback_path(folder, feedback_session)
        if receipt.exists():
            raise ArchiveError("上一批档案已写入，请先补记反馈")
        saved["feedback"] = receipt.name
    if replace_log or not log.exists():
        saved["log"] = _backup(log)
    else:
        saved["log_size"] = log.stat().st_size
    replace_bytes(pending, json.dumps(saved).encode("ascii"))
    try:
        yield
        _sync_dir(folder)
        pending.unlink()
    except Exception:
        recover(folder)
        raise
    try:
        _sync_dir(folder)
    except OSError as exc:
        raise ArchiveCommittedError("档案已写入，无法确认目录同步，请重新载入核对") from exc
