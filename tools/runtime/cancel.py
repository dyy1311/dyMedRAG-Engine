"""操作台终止这一问。HTTP 线程和跑任务的线程不共享调用栈，所以用同一把开关。"""
from __future__ import annotations

import threading
from typing import Any

_local = threading.local()


class CancelSlot:
    """这一问的终止开关。cancel 置位并关掉正在读的模型响应。"""

    def __init__(self) -> None:
        self._event = threading.Event()
        self._lock = threading.Lock()
        self._resp: Any = None

    @property
    def cancelled(self) -> bool:
        return self._event.is_set()

    def cancel(self) -> None:
        self._event.set()
        with self._lock:
            resp = self._resp
        if resp is not None:
            resp.close()

    def bind(self, resp: Any) -> None:
        """模型响应一开始读就挂上。若已经点过终止，立刻关掉。"""
        with self._lock:
            self._resp = resp
            stop = self._event.is_set()
        if stop:
            resp.close()

    def unbind(self) -> None:
        with self._lock:
            self._resp = None


_closing = threading.Event()
_live: list[CancelSlot] = []
_live_lock = threading.Lock()


def closing() -> bool:
    """进程关闭旗已经升起。"""
    return _closing.is_set()


def watch_slot(slot: CancelSlot) -> None:
    """登记这一问的开关。旗已经升起时立刻关掉。"""
    with _live_lock:
        _live.append(slot)
        stop = _closing.is_set()
    if stop:
        slot.cancel()


def forget_slot(slot: CancelSlot) -> None:
    with _live_lock:
        if slot in _live:
            _live.remove(slot)


def reset_closing() -> None:
    """测试把进程旗放下。正式退出不会调用。"""
    _closing.clear()


def mark_closing() -> None:
    """升起进程关闭旗，并关掉已经发出的模型响应。"""
    _closing.set()
    with _live_lock:
        slots = list(_live)
    for slot in slots:
        slot.cancel()


def bind_job_cancel(slot: CancelSlot) -> None:
    """只在跑这一问的线程里调用。别的线程看不见。"""
    _local.slot = slot
    watch_slot(slot)


def clear_job_cancel() -> None:
    slot = getattr(_local, "slot", None)
    if slot is not None:
        forget_slot(slot)
    if hasattr(_local, "slot"):
        delattr(_local, "slot")


def current_cancel() -> CancelSlot | None:
    return getattr(_local, "slot", None)
