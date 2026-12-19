"""LLM HTTP 尝试的观察接口。无需依赖账号、会话或数据库。"""
from __future__ import annotations

import time
from contextlib import contextmanager
from contextvars import ContextVar
from typing import Callable

_observer: ContextVar[tuple[Callable, bool] | None] = ContextVar("llm_observer", default=None)


@contextmanager
def observe_attempts(callback, *, details):
    token = _observer.set((callback, details) if callback else None)
    try:
        yield
    finally:
        _observer.reset(token)


class Attempt:
    """只保留已解码的公开文本，禁止传入请求头、地址、原始帧和异常信息。"""

    def __init__(self, number, stream, slot, payload, timeout):
        binding = _observer.get()
        self.callback = binding[0] if binding else None
        self.number, self.stream = number, stream
        self.started = time.time()
        self.http_status = self.elapsed_ms = None
        self.parts = 0
        self.ended = False
        self.detail = None
        if binding and binding[1]:
            keys = ("model", "temperature", "response_format", "thinking", "enable_thinking",
                    "reasoning_effort", "thinking_budget")
            params = {k: payload[k] for k in keys if k in payload}
            self.detail = {"parameters": dict(params, slot=slot, timeout=timeout), "fragments": []}
        self._publish("running")
        self.clock = time.monotonic()

    def _publish(self, state):
        if self.callback:
            self.callback(self, state)

    def metadata(self, model, usage, finish):
        if isinstance(finish, str) and finish:
            self.ended = True
            if self.detail is not None:
                self.detail["finish_reason"] = finish
        if self.detail is None:
            return
        if isinstance(model, str) and model:
            self.detail["response_model"] = model
        if isinstance(usage, dict):
            for k in ("prompt_tokens", "completion_tokens", "total_tokens"):
                if type(usage.get(k)) is int and usage[k] >= 0:
                    self.detail.setdefault("usage", {})[k] = usage[k]

    def content(self, bit):
        self.parts += 1
        if self.detail is not None:
            self.detail["fragments"].append(bit)

    def finish(self, state):
        self.elapsed_ms = round((time.monotonic() - self.clock) * 1000)
        if state == "ok" and self.stream and not self.ended:
            state = "unconfirmed"
        self._publish(state)
