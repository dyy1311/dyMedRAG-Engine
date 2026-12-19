"""读取 context_config.yaml。缺键或类型不对直接失败。"""
from __future__ import annotations

from copy import deepcopy
from functools import lru_cache
from pathlib import Path
from typing import Any

import yaml

ROOT = Path(__file__).resolve().parents[3]

_INTS = (
    "visible_turns",
    "state_lookup_rounds",
    "task_loop_rounds",
    "tool_feedback_head",
    "tool_feedback_tail",
    "ledger_answer_chars",
    "archive_change_gap",
)
_TABLES = ("ledger", "session_page", "chain_log")
_FORBIDDEN = ("slot_log", "theme_summary")
_LEDGER_FORBIDDEN = ("theme_id", "theme_abstract")
_MODES = ("rapid", "fast", "auto", "deliberate")
_LANGS = ("zh", "en")
# 代码里已经有的工具。配置登记必须正好是这些名字。
MODE_TOOLS = frozenset({
    "cache_query",
    "execute(direct)",
    "execute(chain)",
    "read_ledger",
    "read_portrait",
    "read_recall",
    "host_archive_change",
    "model_archive_change",
    "archive_write",
})
# 主 agent 提示词场景。缺场景或缺少语言即失败。
PROMPT_SCENES = (
    "identity",
    "choose",
    "speak_public",
    "speak_professional",
    "guidance",
    "failed",
    "exit_rewrite",
    "non_medical",
    "summary",
)


class ContextConfigError(RuntimeError):
    """会话上下文配置非法。"""


def load_context_config(*, repo: Path | None = None) -> dict[str, Any]:
    path = (repo or ROOT) / "context_config.yaml"
    if not path.is_file():
        raise ContextConfigError(f"缺少 {path.name}")
    return deepcopy(_parse_context(path.read_text(encoding="utf-8")))


@lru_cache(maxsize=2)
def _parse_context(text: str) -> dict[str, Any]:
    """只缓存通过校验的 YAML。调用方拿到独立副本，配置改动立即生效。"""
    data = yaml.safe_load(text)
    if not isinstance(data, dict) or not isinstance(data.get("context"), dict):
        raise ContextConfigError("context_config.yaml 缺 context")
    cfg = data["context"]
    for key in _INTS:
        if key not in cfg:
            raise ContextConfigError(f"context 缺 {key}")
        value = cfg[key]
        if isinstance(value, bool) or not isinstance(value, int) or value < 1:
            raise ContextConfigError(f"context.{key} 必须是正整数")
    tables = cfg.get("tables")
    if not isinstance(tables, dict):
        raise ContextConfigError("context 缺 tables")
    for name in _FORBIDDEN:
        if name in tables:
            raise ContextConfigError(f"context.tables.{name} 不允许存在")
    for name in _TABLES:
        block = tables.get(name)
        fields = block.get("fields") if isinstance(block, dict) else None
        if not isinstance(fields, list) or not fields or not all(isinstance(item, str) and item for item in fields):
            raise ContextConfigError(f"context.tables.{name}.fields 必须是非空字符串列表")
    ledger_fields = tables["ledger"]["fields"]
    for name in _LEDGER_FORBIDDEN:
        if name in ledger_fields:
            raise ContextConfigError(f"context.tables.ledger 不得含 {name}")
    modes = cfg.get("modes")
    if not isinstance(modes, dict):
        raise ContextConfigError("context 缺 modes")
    for name in _MODES:
        if name not in modes:
            raise ContextConfigError(f"context.modes 缺 {name}")
        tools = modes[name]
        if not isinstance(tools, list) or any(not isinstance(item, str) or not item for item in tools):
            raise ContextConfigError(f"context.modes.{name} 必须是工具名列表")
        unknown = [item for item in tools if item not in MODE_TOOLS]
        if unknown:
            raise ContextConfigError(f"context.modes.{name} 含未知工具 " + ",".join(unknown))
    tools = cfg.get("tools")
    if not isinstance(tools, dict):
        raise ContextConfigError("context 缺 tools")
    registered = set(tools)
    if registered != set(MODE_TOOLS):
        missing = sorted(set(MODE_TOOLS) - registered)
        extra = sorted(registered - set(MODE_TOOLS))
        raise ContextConfigError(
            "context.tools 必须正好登记已实现的工具"
            + (f" 缺 {','.join(missing)}" if missing else "")
            + (f" 多 {','.join(extra)}" if extra else "")
        )
    for name, block in tools.items():
        _require_tool(block, f"context.tools.{name}")
    prompts = cfg.get("prompts")
    if not isinstance(prompts, dict):
        raise ContextConfigError("context 缺 prompts")
    for scene in PROMPT_SCENES:
        if scene not in prompts:
            raise ContextConfigError(f"context.prompts 缺 {scene}")
        _require_langs(prompts[scene], f"context.prompts.{scene}")
    return cfg


def _require_langs(block: Any, label: str) -> None:
    if not isinstance(block, dict):
        raise ContextConfigError(f"{label} 必须是 zh/en 映射")
    for lang in _LANGS:
        text = block.get(lang)
        if not isinstance(text, str) or not text.strip():
            raise ContextConfigError(f"{label} 缺 {lang}")


def context_prompt(scene: str, lang: str, *, repo: Path | None = None, cfg: dict[str, Any] | None = None) -> str:
    """按场景和语言取主 agent 提示词。缺场景或语言即失败。"""
    if lang not in _LANGS:
        raise ContextConfigError("answer_lang 只接受 zh|en")
    prompts = (cfg if cfg is not None else load_context_config(repo=repo))["prompts"]
    if scene not in prompts:
        raise ContextConfigError(f"context.prompts 缺 {scene}")
    return str(prompts[scene][lang])


def user_facing_prompt(scene: str, lang: str, *, repo: Path | None = None) -> str:
    """给用户写正文时，身份在前，场景句子在后。选工具和摘要不用这份。"""
    if scene == "identity":
        raise ContextConfigError("identity 只作前缀")
    cfg = load_context_config(repo=repo)
    head = context_prompt("identity", lang, cfg=cfg).strip()
    body = context_prompt(scene, lang, cfg=cfg).strip()
    return head + "\n" + body


def _require_tool(block: Any, label: str) -> None:
    if not isinstance(block, dict):
        raise ContextConfigError(f"{label} 必须是工具登记")
    for key in ("impl", "how_it_works", "produces"):
        if not isinstance(block.get(key), str) or not str(block[key]).strip():
            raise ContextConfigError(f"{label} 缺 {key}")
    injected = block.get("host_injected")
    if not isinstance(injected, list) or not injected or any(not isinstance(item, str) or not item for item in injected):
        raise ContextConfigError(f"{label}.host_injected 必须是非空字符串列表")
    for key in ("purpose", "when_to_use"):
        _require_langs(block.get(key), f"{label}.{key}")
    args = block.get("args")
    if not isinstance(args, dict):
        raise ContextConfigError(f"{label}.args 必须是映射")
    for arg, rule in args.items():
        if not isinstance(rule, dict):
            raise ContextConfigError(f"{label}.args.{arg} 必须是映射")
        if rule.get("type") not in {"string", "integer"}:
            raise ContextConfigError(f"{label}.args.{arg}.type 必须是 string 或 integer")
        if not isinstance(rule.get("required"), bool):
            raise ContextConfigError(f"{label}.args.{arg}.required 必须是布尔值")
        _require_langs(rule.get("how_to_fill"), f"{label}.args.{arg}.how_to_fill")


def tool_note(name: str, lang: str, *, repo: Path | None = None, cfg: dict[str, Any] | None = None) -> str:
    """拼出该工具的何时使用和传参要求。"""
    if lang not in _LANGS:
        raise ContextConfigError("answer_lang 只接受 zh|en")
    tools = (cfg if cfg is not None else load_context_config(repo=repo))["tools"]
    if name not in tools:
        raise ContextConfigError(f"context.tools 缺 {name}")
    block = tools[name]
    lines = [str(block["when_to_use"][lang]).strip()]
    for arg, rule in (block.get("args") or {}).items():
        need = "必填" if rule["required"] else "可选"
        if lang == "en":
            need = "required" if rule["required"] else "optional"
        lines.append(f"{arg} ({rule['type']}, {need}): {str(rule['how_to_fill'][lang]).strip()}")
    return "\n".join(lines)


def take_tool_args(name: str, raw: Any, *, repo: Path | None = None, cfg: dict[str, Any] | None = None) -> dict[str, Any]:
    """按登记校验模型交来的参数。未登记的键拒绝。"""
    tools = (cfg if cfg is not None else load_context_config(repo=repo))["tools"]
    if name not in tools:
        raise ContextConfigError(f"context.tools 缺 {name}")
    spec = tools[name]["args"]
    if raw is None:
        raw = {}
    if not isinstance(raw, dict):
        raise ContextConfigError(f"{name} 的 args 必须是对象")
    unknown = [key for key in raw if key not in spec]
    if unknown:
        raise ContextConfigError(f"{name} 含未登记参数 " + ",".join(unknown))
    taken: dict[str, Any] = {}
    for arg, rule in spec.items():
        if arg not in raw:
            if rule["required"]:
                raise ContextConfigError(f"{name} 缺参数 {arg}")
            continue
        value = raw[arg]
        if rule["type"] == "integer":
            if isinstance(value, bool) or not isinstance(value, int):
                raise ContextConfigError(f"{name}.{arg} 必须是整数")
        elif not isinstance(value, str):
            raise ContextConfigError(f"{name}.{arg} 必须是字符串")
        taken[arg] = value
    return taken
