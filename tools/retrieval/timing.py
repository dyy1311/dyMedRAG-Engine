"""按调用上下文收集阶段耗时（毫秒），默认关闭。不持有查询或返回值。"""
from contextlib import contextmanager
from contextvars import ContextVar
from time import perf_counter

_current: ContextVar[dict[str, list[float]] | None] = ContextVar("retrieval_times", default=None)


@contextmanager
def capture():
    samples: dict[str, list[float]] = {}
    token = _current.set(samples)
    try:
        yield samples
    finally:
        _current.reset(token)


@contextmanager
def measure(stage: str):
    samples = _current.get()
    if samples is None:
        yield
        return
    start = perf_counter()
    try:
        yield
    finally:
        samples.setdefault(stage, []).append((perf_counter() - start) * 1000)
