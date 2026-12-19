"""LLM complete：copy 自 chunk qa llm.chat 再收口。默认 llm 槽；思考链走 llm_for_thought_chain。"""
from __future__ import annotations

import json
import time
from pathlib import Path
from typing import Any, Callable

import requests

from tools.runtime.audit import AuditError, check_cloud_messages
from tools.runtime.cancel import current_cancel
from tools.runtime.config import ProviderConfigError, resolve_llm
from tools.runtime.events import event
from tools.runtime.llm_trace import Attempt

ROOT = Path(__file__).resolve().parents[2]

DeltaFn = Callable[[str, str], None]


class ProviderError(RuntimeError):
    """网络 / HTTP / 缺 key。"""


class RunCancelled(ProviderError):
    """操作台终止了这一问。子类用 ProviderError，走链失败时会恢复主题快照。"""


def _raise_if_cancelled() -> None:
    slot = current_cancel()
    if slot is not None and slot.cancelled:
        raise RunCancelled("已终止")


def _pause(seconds: float) -> None:
    """重试等待拆成短睡，终止不用等完整段结束。"""
    deadline = time.monotonic() + seconds
    while True:
        _raise_if_cancelled()
        left = deadline - time.monotonic()
        if left <= 0:
            return
        time.sleep(min(0.2, left))


def _iter_sse(resp: requests.Response):
    """解析 OpenAI 兼容 SSE。"""
    for line in resp.iter_lines(decode_unicode=True):
        if not line:
            continue
        if not line.startswith("data:"):
            continue
        data = line[5:].strip()
        if data == "[DONE]":
            return True
        yield json.loads(data)


def _delta_text(chunk: dict[str, Any]) -> tuple[str, str]:
    choices = chunk.get("choices") or []
    if not choices:
        return "", ""
    delta = choices[0].get("delta") or {}
    thinking = delta.get("reasoning_content")
    if thinking is None:
        thinking = delta.get("reasoning")
    content = delta.get("content")
    return str(thinking or ""), str(content or "")


def _new_suffix(prev: str, incoming: str) -> tuple[str, str]:
    """接口若回累计文本，只吐出新增后缀；真增量则原样拼接。换行差异当累计帧。"""
    if not incoming:
        return prev, ""
    if incoming == prev:
        return prev, ""
    if incoming.startswith(prev):
        return incoming, incoming[len(prev) :]
    a = prev.replace("\r\n", "\n").rstrip("\n")
    b = incoming.replace("\r\n", "\n").rstrip("\n")
    if b.startswith(a):
        return incoming, b[len(a) :]
    # 短帧也可能是新内容，例如嵌套对象开头重复的 {"。不能按旧前缀丢弃。
    return prev + incoming, incoming


def _read_stream(resp: requests.Response, on_delta: DeltaFn | None, trace: Attempt) -> str:
    def frames():
        # 区分 [DONE] 与套接字自然 EOF，保留原有返回和回调行为。
        if (yield from _iter_sse(resp)):
            trace.ended = True

    parts: list[str] = []
    think_acc = ""
    content_acc = ""
    try:
        for chunk in frames():
            _raise_if_cancelled()
            thinking, content = _delta_text(chunk)
            first = (chunk.get("choices") or [{}])[0]
            trace.metadata(chunk.get("model"), chunk.get("usage"), first.get("finish_reason"))
            think_acc, think_bit = _new_suffix(think_acc, thinking)
            content_acc, content_bit = _new_suffix(content_acc, content)
            if think_bit and on_delta is not None:
                on_delta("thinking", think_bit)
            if content_bit:
                parts.append(content_bit)
                trace.content(content_bit)
                if on_delta is not None:
                    on_delta("content", content_bit)
    except RunCancelled:
        raise
    except (requests.RequestException, OSError, ValueError):
        _raise_if_cancelled()
        raise
    _raise_if_cancelled()
    return "".join(parts)


REASONING_EFFORTS = frozenset({"low", "high", "max"})


def _apply_thinking(
    payload: dict[str, Any],
    *,
    enable_thinking: bool,
    base_url: str,
    reasoning_effort: str | None = None,
    thinking_budget: int | None = None,
) -> None:
    """按端点方言开思维与强度。

    DeepSeek：thinking.type + reasoning_effort。
    千问：enable_thinking + thinking_budget（token 数来自调用方配置）。
    """
    effort = str(reasoning_effort or "").strip().lower()
    if effort and effort not in REASONING_EFFORTS:
        raise ProviderError(f"reasoning_effort 只接受 low|high|max，得到 {reasoning_effort}")
    if not enable_thinking:
        if "api.deepseek.com" in base_url:
            payload["thinking"] = {"type": "disabled"}
        return
    if "api.deepseek.com" in base_url:
        payload["thinking"] = {"type": "enabled"}
        if effort:
            payload["reasoning_effort"] = effort
        return
    payload["enable_thinking"] = True
    if thinking_budget is None:
        raise ProviderError("千问开启思维须传 thinking_budget")
    payload["thinking_budget"] = int(thinking_budget)


def complete(
    messages: list[dict[str, str]],
    *,
    output_schema: dict | None = None,
    timeout: int | None = None,
    repo: Path | None = None,
    enable_thinking: bool = False,
    reasoning_effort: str | None = None,
    thinking_budget: int | None = None,
    on_delta: DeltaFn | None = None,
    slot: str = "llm_for_thought_chain",
) -> str:
    """OpenAI 兼容 chat/completions。output_schema 非空时发 JSON mode。

    云端模型统一按 runtime.audit.enforce_cloud_fields 决定是否检查消息。
    开启思维、提供增量回调或绑定取消开关时走 SSE，思维过程在 reasoning_content，动作 JSON 在 content。
    """
    repo = repo or ROOT
    slot = slot.strip()
    try:
        model, base_url, api_key, rt = resolve_llm(repo=repo, slot=slot)
        provider = rt["providers"][slot]["provider"]
        if provider == "cloud":
            check_cloud_messages(messages, rt)
    except ProviderConfigError as exc:
        raise ProviderError(str(exc)) from exc
    contracts = rt.get("contracts") or {}
    timeout_sec = int(timeout if timeout is not None else contracts.get("timeout_sec") or 30)
    retries = int(contracts.get("max_retries") or 2)
    backoff = float(contracts.get("retry_backoff_sec") or 1.5)
    url = f"{base_url.rstrip('/')}/chat/completions"
    stream = enable_thinking or on_delta is not None or current_cancel() is not None
    payload: dict[str, Any] = {"model": model, "messages": messages, "temperature": 0}
    if output_schema is not None:
        payload["response_format"] = {"type": "json_object"}
    _apply_thinking(
        payload,
        enable_thinking=enable_thinking,
        base_url=base_url,
        reasoning_effort=reasoning_effort,
        thinking_budget=thinking_budget,
    )
    if stream:
        payload["stream"] = True
    last: Exception | None = None
    started = time.monotonic()
    attempts = 0
    headers = {"Authorization": f"Bearer {api_key}"}
    req_timeout: int | tuple[int, int] = (15, timeout_sec) if stream else timeout_sec
    for attempt in range(retries + 1):
        attempts = attempt + 1
        resp: requests.Response | None = None
        cancel_slot = current_cancel()
        trace = None
        state = "failed"
        try:
            _raise_if_cancelled()
            trace = Attempt(attempts, stream, slot, payload, req_timeout)
            resp = requests.post(
                url,
                headers=headers,
                json=payload,
                timeout=req_timeout,
                stream=stream,
            )
            trace.http_status = resp.status_code
            if cancel_slot is not None:
                cancel_slot.bind(resp)
            _raise_if_cancelled()
            if resp.status_code == 200:
                if stream:
                    text = _read_stream(resp, on_delta, trace)
                else:
                    data = resp.json()
                    first = data["choices"][0]
                    text = str(first["message"]["content"])
                    trace.metadata(data.get("model"), data.get("usage"), first.get("finish_reason"))
                    trace.content(text)
                _raise_if_cancelled()
                event(
                    capability="llm",
                    provider=provider,
                    model=model,
                    latency_ms=int((time.monotonic() - started) * 1000),
                    retries=attempts - 1,
                    degraded=False,
                    body=text,
                )
                state = "ok"
                return text
            state = "http_error"
            last = ProviderError(f"HTTP {resp.status_code}: {resp.text[:200]}")
        except RunCancelled:
            state = "cancelled"
            raise
        except AuditError:
            raise
        except (requests.RequestException, OSError, KeyError, ValueError) as exc:
            if cancel_slot is not None and cancel_slot.cancelled:
                state = "cancelled"
                raise RunCancelled("已终止") from exc
            if isinstance(exc, requests.Timeout):
                state = "timeout"
            elif isinstance(exc, (KeyError, ValueError)):
                state = "invalid_response"
            elif stream and resp is not None:
                state = "stream_error"
            else:
                state = "connection_error"
            last = ProviderError(str(exc))
        except (TypeError, IndexError):
            state = "invalid_response"
            raise
        finally:
            if cancel_slot is not None:
                cancel_slot.unbind()
            try:
                if resp is not None:
                    resp.close()
            finally:
                if trace is not None:
                    trace.finish(state)
        if attempt < retries:
            _pause(backoff * (2 ** attempt))
    raise ProviderError(f"LLM 调用失败：{last}")
