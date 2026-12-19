"""读 agent_config / patient_config。"""
from __future__ import annotations

from pathlib import Path
from typing import Any

import yaml

ROOT = Path(__file__).resolve().parents[3]


class ThoughtChainError(RuntimeError):
    """思考链宿主错误。"""


def load_agent(*, repo: Path | None = None) -> dict[str, Any]:
    path = (repo or ROOT) / "agent_config.yaml"
    data = yaml.safe_load(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict) or "thinking_guide" not in data or "portrait" not in data:
        raise ThoughtChainError("agent_config.yaml 缺思考链 schema")
    if "patient" in data or "trackers" in data:
        raise ThoughtChainError("个体槽不得放进 agent_config.yaml")
    return data


REASONING_EFFORTS = frozenset({"low", "high", "max"})
ANSWER_LANGS = frozenset({"zh", "en"})


def loop_int(agent: dict[str, Any], key: str) -> int:
    """loop 下的正整数帽。缺键或 <=0 即配置错误。"""
    val = int(agent["loop"][key])
    if val < 1:
        raise ThoughtChainError(f"loop.{key} 必须 >= 1")
    return val


def loop_confidence(agent: dict[str, Any]) -> float:
    """自我审查采纳门槛。缺键、布尔或超出 0 到 1 即配置错误。"""
    raw = agent["loop"]["self_review_min_confidence"]
    if isinstance(raw, bool) or not isinstance(raw, (int, float)):
        raise ThoughtChainError("loop.self_review_min_confidence 必须是 0 到 1 的数")
    val = float(raw)
    if val < 0 or val > 1:
        raise ThoughtChainError("loop.self_review_min_confidence 必须在 0 到 1 之间")
    return val


def loop_bool(agent: dict[str, Any], key: str) -> bool:
    """loop 下的布尔开关。缺键或非 bool 即配置错误。"""
    val = agent["loop"][key]
    if type(val) is not bool:
        raise ThoughtChainError(f"loop.{key} 必须是 true|false")
    return val


def loop_effort(agent: dict[str, Any]) -> str:
    """loop.reasoning_effort。缺键或不在 low|high|max 即配置错误。"""
    effort = str(agent["loop"]["reasoning_effort"]).strip()
    if effort not in REASONING_EFFORTS:
        raise ThoughtChainError("loop.reasoning_effort 必须是 low|high|max")
    return effort


def loop_lang(agent: dict[str, Any]) -> str:
    """loop.answer_lang。缺键或不在 zh|en 即配置错误。"""
    lang = str(agent["loop"]["answer_lang"]).strip()
    if lang not in ANSWER_LANGS:
        raise ThoughtChainError("loop.answer_lang 必须是 zh|en")
    return lang


def lang_text(block: Any, lang: str, *, name: str) -> str:
    """从 {zh, en} 映射取正文。缺键或空串即配置错误。"""
    if not isinstance(block, dict):
        raise ThoughtChainError(f"{name} 须为 {{zh, en}} 映射")
    text = str(block.get(lang) or "").strip()
    if not text:
        raise ThoughtChainError(f"{name}.{lang} 不能空")
    return text


def apply_loop_overrides(
    agent: dict[str, Any],
    *,
    chain: bool | None = None,
    chain_id: str | None = None,
    reasoning_effort: str | None = None,
    enable_thinking: bool | None = None,
    answer_lang: str | None = None,
) -> None:
    """CLI 显式覆盖 loop。None 表示沿用 yaml。医学链填写强制开思维；画像链沿用调用方的思考开关。"""
    loop = agent["loop"]
    if chain is not None:
        if type(chain) is not bool:
            raise ThoughtChainError("loop.chain 必须是 true|false")
        loop["chain"] = chain
    if enable_thinking is not None:
        if type(enable_thinking) is not bool:
            raise ThoughtChainError("loop.enable_thinking 必须是 true|false")
        loop["enable_thinking"] = enable_thinking
    if chain_id != "portrait" and loop_bool(agent, "chain"):
        if enable_thinking is False:
            raise ThoughtChainError("医学链填写时不能关思考开关")
        loop["enable_thinking"] = True
    if reasoning_effort is not None:
        effort = str(reasoning_effort).strip()
        if effort not in REASONING_EFFORTS:
            raise ThoughtChainError("loop.reasoning_effort 必须是 low|high|max")
        loop["reasoning_effort"] = effort
    if answer_lang is not None:
        lang = str(answer_lang).strip()
        if lang not in ANSWER_LANGS:
            raise ThoughtChainError("loop.answer_lang 必须是 zh|en")
        loop["answer_lang"] = lang
    loop_bool(agent, "chain")
    loop_bool(agent, "enable_thinking")
    loop_effort(agent)
    loop_lang(agent)


def loop_thinking_budget(agent: dict[str, Any]) -> int:
    """千问 thinking_budget：按 reasoning_effort 档取 token 数。"""
    effort = loop_effort(agent)
    table = agent["loop"]["thinking_budget"]
    if effort not in table:
        raise ThoughtChainError(f"loop.thinking_budget 无档 {effort}")
    val = int(table[effort])
    if val < 1:
        raise ThoughtChainError(f"loop.thinking_budget.{effort} 必须 >= 1")
    return val


def load_n4_collections(*, repo: Path | None = None) -> list[str]:
    """fill_chain_tools.collections 的运行时枚举，同源 rag_config，不另抄名单。"""
    from tools.retrieval.config import load_rag
    from tools.route.route import bundle_collections, n4_collection_names

    root = repo or ROOT
    rag = load_rag(root)
    corpus = yaml.safe_load((root / "corpus_config.yaml").read_text(encoding="utf-8"))
    if not isinstance(corpus, dict):
        raise ThoughtChainError("corpus_config.yaml 不是映射")
    return n4_collection_names(bundle_collections(rag, corpus))


def load_patient_schema(*, repo: Path | None = None) -> dict[str, Any]:
    path = (repo or ROOT) / "patient_config.yaml"
    data = yaml.safe_load(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict) or "patient" not in data:
        raise ThoughtChainError("patient_config.yaml 缺个体槽 schema")
    if "thinking_guide" in data or "fill_chain_tools" in data:
        raise ThoughtChainError("思考链不得放进 patient_config.yaml")
    return data
