"""云端模型可选的禁键检查和独立的报文校验。"""
from __future__ import annotations

from pathlib import Path
from typing import Any

from tools.runtime.config import ProviderConfigError, load_runtime

ROOT = Path(__file__).resolve().parents[2]


class AuditError(RuntimeError):
    """白名单拒绝，零 HTTP。"""


def _collect_keys(obj: Any) -> set[str]:
    out: set[str] = set()
    if isinstance(obj, dict):
        for k, v in obj.items():
            out.add(str(k))
            out |= _collect_keys(v)
    elif isinstance(obj, list):
        for item in obj:
            out |= _collect_keys(item)
    return out


def forbidden_fields(*, repo: Path | None = None) -> set[str]:
    rt = load_runtime(repo=repo or ROOT)
    return {str(x) for x in ((rt.get("audit") or {}).get("cloud_forbidden_fields") or [])}


def check_object(obj: Any, *, repo: Path | None = None) -> None:
    bad = _collect_keys(obj) & forbidden_fields(repo=repo)
    if bad:
        raise AuditError("出网对象含禁键: " + ",".join(sorted(bad)))


def check_messages(messages: list[dict[str, str]], *, repo: Path | None = None) -> None:
    _check_message_names(messages, forbidden_fields(repo=repo))


def check_cloud_messages(messages: list[dict[str, str]], runtime: dict[str, Any]) -> None:
    """沿用本次模型解析所读的配置，不重新读取磁盘。"""
    audit = runtime.get("audit")
    if not isinstance(audit, dict) or not isinstance(audit.get("enforce_cloud_fields"), bool):
        raise ProviderConfigError("runtime.audit.enforce_cloud_fields 必须是布尔值")
    if not audit["enforce_cloud_fields"]:
        return
    names = audit.get("cloud_forbidden_fields")
    if not isinstance(names, list) or not names or not all(isinstance(n, str) and n.strip() for n in names):
        raise ProviderConfigError("runtime.audit.cloud_forbidden_fields 必须是非空字符串列表")
    _check_message_names(messages, names)


def _check_message_names(messages: list[dict[str, str]], names: list[str] | set[str]) -> None:
    for msg in messages:
        content = str(msg.get("content") or "")
        for name in names:
            token = f'"{name}"'
            if token in content:
                raise AuditError(f"messages 含禁键形态 {token}")


class OutboundPayload:
    @staticmethod
    def check(
        messages: list[dict[str, str]],
        *,
        attachment: dict | None = None,
        repo: Path | None = None,
    ) -> None:
        check_messages(messages, repo=repo)
        if attachment is not None:
            check_object(attachment, repo=repo)
