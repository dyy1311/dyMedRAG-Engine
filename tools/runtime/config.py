"""读 runtime_config 的模型槽。"""
from __future__ import annotations

import os
from pathlib import Path
from typing import Any

import yaml

ROOT = Path(__file__).resolve().parents[2]


class ProviderConfigError(RuntimeError):
    """配置非法或缺密钥。"""


# 正式运行的四槽。键名即职责：主会话、画像链、分析链、变更链。
_OFFICIAL_SLOTS = (
    "llm_session_main",
    "llm_portrait_chain",
    "llm_analysis_chain",
    "llm_archive_change",
)


def _missing_official_slots(providers: dict) -> list[str]:
    return [name for name in _OFFICIAL_SLOTS if name not in providers]


def load_runtime(*, repo: Path | None = None) -> dict[str, Any]:
    path = (repo or ROOT) / "runtime_config.yaml"
    data = yaml.safe_load(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict) or "runtime" not in data:
        raise ProviderConfigError("runtime_config.yaml 缺 runtime")
    runtime = data["runtime"]
    providers = runtime.get("providers") if isinstance(runtime, dict) else None
    # 仓库里的正式配置必须四槽齐。其它文件只要写了其中一槽，也必须四槽齐。
    # 只写 rerank 的测试文件不在此列。
    root = (repo or ROOT).resolve()
    official = root == ROOT.resolve()
    named = isinstance(providers, dict) and any(name in providers for name in _OFFICIAL_SLOTS)
    if official or named:
        if not isinstance(providers, dict):
            raise ProviderConfigError("runtime_config.yaml 缺 providers")
        missing = _missing_official_slots(providers)
        if missing:
            raise ProviderConfigError("缺模型槽 " + ",".join(missing))
    return runtime


def _env(name: str, *, repo: Path) -> str:
    if os.environ.get(name):
        return str(os.environ[name])
    env_path = repo / ".env"
    if not env_path.is_file():
        return ""
    for line in env_path.read_text(encoding="utf-8").splitlines():
        key, sep, value = line.partition("=")
        if sep and key.strip() == name:
            return value.strip().strip('"').strip("'")
    return ""


def resolve_rerank(*, repo: Path | None = None) -> tuple[str, str, str, dict[str, Any]]:
    """返回 model, base_url, api_key, runtime 段。本阶段只接受 cloud。"""
    repo = repo or ROOT
    rt = load_runtime(repo=repo)
    conf = (rt.get("providers") or {}).get("rerank") or {}
    provider = str(conf.get("provider") or "")
    if provider != "cloud":
        raise ProviderConfigError("rerank.provider 本阶段只接受 cloud")
    model = str(conf.get("model") or "")
    base_url = str(conf.get("base_url") or "")
    if not model or not base_url:
        raise ProviderConfigError("rerank 槽缺 model/base_url")
    key_name = str(conf.get("api_key_env") or "")
    api_key = _env(key_name, repo=repo)
    if not api_key:
        raise ProviderConfigError(f"缺少 {key_name}")
    return model, base_url, api_key, rt


def resolve_llm(
    *, repo: Path | None = None, slot: str
) -> tuple[str, str, str, dict[str, Any]]:
    """返回 model, base_url, api_key, runtime 段。缺槽直接失败，不改用其它槽。"""
    repo = repo or ROOT
    rt = load_runtime(repo=repo)
    name = str(slot).strip()
    if not name:
        raise ProviderConfigError("缺模型槽名")
    conf = (rt.get("providers") or {}).get(name) or {}
    provider = str(conf.get("provider") or "")
    if provider not in {"local", "cloud"}:
        raise ProviderConfigError(f"{name}.provider 只接受 local|cloud")
    model = str(conf.get("model") or "")
    base_url = str(conf.get("base_url") or "")
    if not model or not base_url:
        raise ProviderConfigError(f"{name} 槽缺 model/base_url")
    key_name = str(conf.get("api_key_env") or "")
    api_key = _env(key_name, repo=repo) if provider == "cloud" else ""
    if provider == "cloud" and not api_key:
        raise ProviderConfigError(f"缺少 {key_name}")
    return model, base_url, api_key, rt
