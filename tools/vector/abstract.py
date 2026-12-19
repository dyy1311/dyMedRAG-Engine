"""unit_abstract 接口与配置槽（本轮不调模型）。

Wiki 在生成节点摘要时通过 runtime 解析专用槽。
上限与干节点输入策略见 rag_config.wiki_abstract。
"""
from __future__ import annotations

from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from typing import Callable

import yaml

_ROOT = Path(__file__).resolve().parents[2]
WIKI_LLM_SLOT = "llm_wiki"


@lru_cache(maxsize=1)
def wiki_abstract_config() -> dict:
    """rag_config.wiki_abstract，缺键即失败。"""
    data = yaml.safe_load((_ROOT / "rag_config.yaml").read_text(encoding="utf-8"))
    spec = data["wiki_abstract"]
    if not isinstance(spec, dict):
        raise ValueError("rag_config.wiki_abstract 必须是映射")
    for key in ("max_chars", "child_abstract_max", "descendant_char_max"):
        if key not in spec:
            raise ValueError(f"rag_config.wiki_abstract 缺 {key}")
    return spec


class _ConfigKeys:
    """测试与调用方读 CONFIG_KEYS；数值以 rag_config.wiki_abstract 为准。"""

    def __getitem__(self, key: str):
        if key == "runtime_llm_slot":
            return WIKI_LLM_SLOT
        if key == "env_api_key":
            from tools.runtime.config import load_runtime

            return load_runtime()["providers"][WIKI_LLM_SLOT]["api_key_env"]
        spec = wiki_abstract_config()
        mapping = {
            "unit_abstract_max_chars": int(spec["max_chars"]),
            "child_abstract_max": int(spec["child_abstract_max"]),
            "descendant_char_max": int(spec["descendant_char_max"]),
        }
        return mapping[key]


CONFIG_KEYS = _ConfigKeys()


@dataclass(frozen=True)
class AbstractRequest:
    """一次摘要请求。"""

    corpus_id: str
    unit_id: str
    unit_title: str
    leaf_text: str
    layer: str


@dataclass(frozen=True)
class AbstractResult:
    unit_abstract: str
    abstract_source: str  # generated | extracted | none
    content_hash: str


# 有子节点但无正文、输入空：不调模型，写入这条固定句（不是 generated）
EMPTY_MATERIAL_ABSTRACT = "前言目录栏无正文内容"


@dataclass(frozen=True)
class AbstractPlan:
    """节点摘要怎么写。needs_llm 仅 generated。"""

    source: str  # none | extracted | generated
    input_kind: str  # none | title_list | own_body | child_abstracts | descendant_text | empty_material
    input_cap: int | None = None  # child_abstracts 时取前 N 条子摘要

    @property
    def needs_llm(self) -> bool:
        return self.source == "generated"


def is_empty_echo_abstract(text: str) -> bool:
    """LLM 空输入拒写或提示词回声，不是知识摘要。"""
    t = (text or "").strip()
    if not t or t == EMPTY_MATERIAL_ABSTRACT:
        return False
    # 论文在报告「研究未给出某证据」，不是拒写
    if any(k in t for k in ("荟萃分析", "随机对照", "RCT", "疗效证据")) and "节点" not in t:
        return False
    if "请提供" in t and "材料" in t:
        return True
    if "我才能据" in t:
        return True
    if any(k in t for k in ("也许应生成", "不能编造", "似乎没有材料", "最安全：")):
        return True
    missing = any(
        k in t
        for k in (
            "未提供",
            "未收到",
            "无可用",
            "没有正文",
            "材料为空",
            "材料为残缺",
            "缺少节点",
            "缺少当前节点",
            "缺少可用",
            "无选定材料",
            "材料不足",
            "暂无可用",
            "暂无正文",
            "节点材料为空",
        )
    )
    cannot = any(
        k in t
        for k in (
            "无法生成",
            "无法提炼",
            "无法概括",
            "无法确定",
            "无法判断",
            "无法基于",
            "暂无可提炼",
            "无可提炼",
            "无法据实",
        )
    )
    if missing and cannot:
        return True
    if "未提供可概括的节点材料" in t or "未提供可提炼" in t:
        return True
    return False


# 与 structure._L56_STRUCT 对齐：文献真章只有这两个结构标题
_L56_ROOT_TITLES = frozenset({"摘要", "正文"})


def extracted_document_catalog(unit: dict, children: list[dict]) -> str:
    """书根 extracted 摘要：书名/篇名 + 章标题。不调模型。

    L1/L4：全部直接子标题（教材真章）。
    L5/L6：只留「摘要」「正文」。编号节会被 `_NUM1` 抬成 document 的 lv1 兄弟，
    那是检索树，不是 L0 目录该展开的章；编号节走 disclose --level 1。
    """
    work = str(unit.get("work_title") or unit.get("unit_title") or "")
    layer = str(unit.get("layer") or "")
    titles = []
    for child in children:
        title = str(child.get("unit_title") or "").strip()
        if not title:
            continue
        if layer in ("L5", "L6") and title not in _L56_ROOT_TITLES:
            continue
        titles.append(title)
    lines = [work] if work else []
    lines.extend(titles)
    return "\n".join(lines)


def fill_extracted_documents(units: list[dict]) -> None:
    """c2v 在 payload.attach 之后写入 document 根目录，避免 wiki 未跑时 L0 无标题。"""
    by_id = {str(unit.get("unit_id") or ""): unit for unit in units}
    for unit in units:
        if str(unit.get("unit_level_name") or "") != "document":
            continue
        children = [
            by_id[cid]
            for cid in (unit.get("child_unit_ids") or [])
            if cid in by_id
        ]
        text = extracted_document_catalog(unit, children)
        unit["unit_abstract"] = text
        unit["abstract_source"] = "extracted" if text else "none"


def plan_abstract(
    *,
    unit_level_name: str,
    has_children: bool,
    has_own_text: bool,
    descendant_chars: int = 0,
) -> AbstractPlan:
    """按节点角色决定摘要来源与输入。has_own_text=本节点挂载正文，不含子孙。"""
    spec = wiki_abstract_config()
    if unit_level_name == "document":
        return AbstractPlan("extracted", "title_list")
    if not has_children:
        if has_own_text:
            return AbstractPlan("generated", "own_body")
        return AbstractPlan("none", "none")
    if has_own_text:
        return AbstractPlan("generated", "own_body")
    if descendant_chars <= 0:
        # 有子无正文且子孙 0 字：不走 LLM，写固定句
        return AbstractPlan("extracted", "empty_material")
    if descendant_chars <= int(spec["descendant_char_max"]):
        return AbstractPlan("generated", "descendant_text")
    return AbstractPlan(
        "generated",
        "child_abstracts",
        input_cap=int(spec["child_abstract_max"]),
    )


def generate_abstract(
    req: AbstractRequest,
    *,
    call_llm: Callable[[str], str] | None = None,
    max_chars: int | None = None,
) -> AbstractResult:
    """生成短摘要。未注入 call_llm 时返回空槽（none），不发起网络。

    空输入不 call_llm，也不把拒写原文落成 generated。
    """
    import hashlib

    if max_chars is None:
        max_chars = int(wiki_abstract_config()["max_chars"])

    def _empty_material() -> AbstractResult:
        text = EMPTY_MATERIAL_ABSTRACT
        digest = hashlib.sha256(text.encode("utf-8")).hexdigest()
        return AbstractResult(text, "extracted", digest)

    if call_llm is None:
        return AbstractResult("", "none", "")
    if not (req.leaf_text or "").strip():
        return _empty_material()
    raw = call_llm(req.leaf_text)
    text = (raw or "").strip()
    if len(text) > max_chars:
        text = text[:max_chars]
    if is_empty_echo_abstract(text):
        return _empty_material()
    digest = hashlib.sha256(text.encode("utf-8")).hexdigest() if text else ""
    return AbstractResult(text, "generated" if text else "none", digest)
