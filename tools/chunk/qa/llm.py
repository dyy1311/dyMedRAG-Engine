#!/usr/bin/env python3
"""llm.py — 审核用 OpenAI 兼容客户端与批处理解析（0012 §7.6/§13）。

职责边界：
  - 只负责「把送审包发给模型、把模型输出解析成台账行」；
  - 不读写 A11、不决定放回顺序（那是 `apply.py` 的事）；
  - ② 初审和⑤出门抽查使用 `llm`，③ 终审使用 `llm_final`。
    终审槽不可用时按失败包处理，保留未决项。

失败语义：单次调用失败重试 2 次；仍失败 → 该包全部条目判 `unsure`
（禁止伪造成 `certain`，见 spec §7.7）。
"""
from __future__ import annotations

import json
import os
import re
import time
from pathlib import Path
from typing import Any, Callable, Iterable

from concurrent.futures import ThreadPoolExecutor

import requests
import yaml

from tools.chunk.qa.ledger import TIERS, Row, make_review_id, seal
from tools.corpus.clean.text_patterns import parallel_terms

ROOT = Path(__file__).resolve().parents[3]
RUNTIME_PATH = ROOT / "runtime_config.yaml"

VERDICTS = ("keep", "reclassify", "unsure")
# ②-1 不得作为目标的类型（保持 ① 的语义边界）
UNKNOWN_FORBIDDEN_TARGETS = frozenset({
    "body", "blank", "unknown_need_review", "need_human",
    "container", "administrative", "package_label"})
# 模型任何阶段都不得把 need_human 当目标（终态只能由 ⑤ 合成时写入）
NEED_HUMAN = "need_human"


class LLMError(RuntimeError):
    """模型槽缺失或调用失败。"""


def _runtime() -> dict[str, Any]:
    if not RUNTIME_PATH.exists():
        raise LLMError(f"缺少配置文件: {RUNTIME_PATH}")
    return yaml.safe_load(RUNTIME_PATH.read_text(encoding="utf-8"))


def _env(name: str) -> str:
    """读 .env（不落盘密钥）；进程环境优先。"""
    if os.environ.get(name):
        return str(os.environ[name])
    env_path = ROOT / ".env"
    if not env_path.exists():
        return ""
    for line in env_path.read_text(encoding="utf-8").splitlines():
        key, sep, value = line.partition("=")
        if sep and key.strip() == name:
            return value.strip().strip('"').strip("'")
    return ""


def resolve_slot(slot: str = "llm") -> tuple[str, str, str]:
    """解析能力槽 → (model, base_url, api_key)；缺槽抛 LLMError。"""
    providers = (_runtime().get("runtime") or {}).get("providers") or {}
    conf = providers.get(slot)
    if not isinstance(conf, dict):
        raise LLMError(f"runtime_config 缺少能力槽: {slot}")
    model = str(conf.get("model") or "")
    base_url = str(conf.get("base_url") or "")
    if not model or not base_url:
        raise LLMError(f"能力槽 {slot} 缺 model/base_url")
    api_key = _env(str(conf.get("api_key_env") or ""))
    if not api_key:
        raise LLMError(f"缺少 {conf.get('api_key_env')}（.env）")
    return model, base_url, api_key


def has_slot(slot: str) -> bool:
    try:
        resolve_slot(slot)
    except LLMError:
        return False
    return True


def chat(messages: list[dict[str, str]], *, slot: str = "llm",
         timeout: int = 240, retries: int = 2) -> str:
    """单次对话调用（OpenAI 兼容）；失败重试后抛 LLMError。

    超时默认 240 秒：token-plan flash 对审核包实测约 150 秒才返回，
    60 秒会整包 Read timeout，台账被写成 eval_error。
    """
    model, base_url, api_key = resolve_slot(slot)
    url = f"{base_url.rstrip('/')}/chat/completions"
    payload = {"model": model, "messages": messages, "temperature": 0}
    last: Exception | None = None
    for attempt in range(retries + 1):
        try:
            resp = requests.post(url, headers={"Authorization": f"Bearer {api_key}"},
                                 json=payload, timeout=timeout)
            if resp.status_code == 200:
                return str(resp.json()["choices"][0]["message"]["content"])
            last = LLMError(f"HTTP {resp.status_code}: {resp.text[:200]}")
        except (requests.RequestException, OSError, KeyError, ValueError) as exc:
            last = exc
    raise LLMError(f"LLM 调用失败：{last}")


# ---------------------------------------------------------------------------
# 提示词与解析
# ---------------------------------------------------------------------------
CONTENT_TYPE_GUIDE = (
    "cover--前部元信息区整体：封面、版权页、版次、ISBN、出版方、作者、前言前的零散元信息/"
    "copyright--版权/许可声明，单独一行版权/许可声明优先用该条目/"
    "toc--目录行族：点线+页码、1.1: 标题 式目录/"
    "heading--内容性结构标题：章/节名（# 标题或粗体短行），不是模板标题/"
    "preface--前言/序言/本套教材出版说明/"
    "acknowledgements--致谢/同行评审名单/基金与资助声明（funding、grant、资助、基金编号）/"
    "contributors--作者/编者/出版人员/"
    "index--索引：术语 + 行末页码（含多页码）/"
    "appendix--附录/术语表（Glossary）/"
    "references--参考文献/参考书目/参考文献列表，单条/局部参考文献优先用本条目/"
    "exercise--练习题/学习目标/"
    "navigation--站点/模板导航：Home > …、infopage、本章目标测试/本节数字资源/本章思维导图/"
    "boilerplate--模板噪声：页码、图片占位/图片版权、章边界重复短行、≤5 字符孤行、"
    "图注/图标签（figure label）/声明、H5P 占位、头部窗口外的元数据行/"
    "off_topic--与本书主题无关的内容（跑题、错页、他书片段）/"
    "back_matter--后部拓展区整体：文末的总参考文献/索引/术语表/附录/致谢/推荐拓展/"
    "table--表格结构之一（仅当文本含 <table> 标签时使用）"
)

CONTENT_TYPE_RULE = (
    "只能使用上面列出的 content_type，禁止自造或改写类型名"
    "（如 funding_statement、peer_reviewers、figure_label 均为非法值）；"
    "无法归类时用 decision=unsure，不要把猜测写进 final_content_type。\n"
)

MIXED_LINE_RULE = (
    "若同一行同时含可独立理解的医学教学说明和无关的商业推广，整行只判一种类型会丢失正文或混入广告。"
    "此时用 decision=unsure、confidence_tier=unsure、final_content_type=null，说明冲突并指出该行。"
    "只在广告中提到医学名词不算独立教学说明。上下文中的推广不影响单元内的正文。\n"
)

LIST_RULE = (
    "\n参考前后行判断列表续句和并列短语。不能仅因无标点、未独立成句或形似表格单元就判为模板。"
    "连续列举的教学分项属于 body。只有分别引领后续段落的短语才是小节标题，"
    "相邻各项之间没有各自的正文时，不要判为一组小节标题。目录、图签、页眉和导航仍属非正文。证据不足用 unsure。\n"
)
_BULLETS = ("• ", "◦ ", "- ", "* ")


def _list_context(packet: Row, unit: Row) -> str:
    """只使用邻行和本地排版标记。结构冲突可送复核，不能据此认定是正文。"""
    if (not str(packet.get("group")).startswith(("l1_", "l4_"))
            or unit.get("initial_content_type") != "body"
            or unit.get("line_start") != unit.get("line_end")):
        return ""
    before = (unit.get("context_before") or "").split("\n")
    after = (unit.get("context_after") or "").split("\n")
    prev = next((s.strip() for s in reversed(before) if s.strip()), "")
    following = next((s.strip() for s in after if s.strip()), "")
    text = (unit.get("content") or "").strip()
    if (prev.startswith(_BULLETS) and prev[-1].isalpha()
            and following.startswith(_BULLETS) and " " in text
            and re.fullmatch(r"[a-z][^<>\n]+[.!?]", text)):
        return "列表续句"
    if unit.get("parallel_term") or (
            not before[-1].strip() and not after[0].strip() and parallel_terms(prev, text, following)):
        return "并列短语"
    return ""


UNIT_SYSTEM_PROMPT = (
    "你是严格的医学语料审核员。输入是一个 JSON，含若干待判单元（每个单元有 review_id、"
    "行号区间 line_start/line_end、原文 content、以及只作参考的 context_before/context_after）。\n"
    "对每个单元独立判断：\n"
    "- keep：是正常医学正文，保留 body。\n"
    "- reclassify：是非正文，给出 final_content_type（" + CONTENT_TYPE_GUIDE + "）。\n"
    "- unsure：无法确定，交终审。\n"
    + CONTENT_TYPE_RULE + MIXED_LINE_RULE +
    "confidence_tier 三档：certain（证据充分，有明确结构标记/关键词）/ probable（可靠语义推断）"
    "/ unsure（不确定/两类证据冲突）。\n"
    "上下文不属于判定区间，不得据此扩大解释。\n"
    "保留正文只能 decision=keep，禁止输出 final_content_type=body\n"
    "每个输入单元必须输出一条、review_id 原样返回\n"
    "只输出 JSON：{\"results\":[{\"review_id\":\"BR-...\",\"decision\":\"keep|reclassify|unsure\","
    "\"final_content_type\":null,\"confidence_tier\":\"certain|probable|unsure\","
    "\"reason\":\"一句话\",\"evidence_lines\":[行号]}]}"
)

RANGE_SYSTEM_PROMPT = (
    "你是严格的医学语料区块分类员。输入是带原始行号的片段，每行形如「00123 | 原文」，"
    "这些行已被人工标记为「排除医学语料正文但无法归类」（unknown_need_review）。\n"
    "按行号区间给出 content_type：" + CONTENT_TYPE_GUIDE + "。\n"
    "禁止输出 body、unknown_need_review、blank；必须覆盖输入中出现的每一个 unknown 行号；"
    "无法判断的区间也要给出并标 confidence_tier=unsure，不要省略；"
    "行号可能跳号（content_numbered 只含 unknown 行），segment 不要跨越未出现的行号。\n"
    + CONTENT_TYPE_RULE +
    "confidence_tier 三档：certain（证据充分，有明确结构标记/关键词）/ probable（可靠语义推断）"
    "/ unsure（不确定/两类证据冲突）。\n"
    "每个输入单元必须输出一条、review_id 原样返回\n"
    "只输出 JSON：{\"segments\":[{\"line_start\":1,\"line_end\":2,"
    "\"content_type\":\"appendix\",\"confidence_tier\":\"certain\",\"reason\":\"一句话\"}]}"
)

FINAL_SYSTEM_PROMPT = (
    "你是医学语料含义审查的第二审核员。输入单元已由一审标为 unsure。"
    "请独立判断该区间是否为正常医学资料正文（含医学/生物/化学/统计及基础科学主题相关正文）。\n"
    "- keep：保留 body；\n"
    "- reclassify：给出 final_content_type（" + CONTENT_TYPE_GUIDE + "）；\n"
    "- unsure：仍无法确定（只写在 decision，不要写进 final_content_type）。\n"
    + CONTENT_TYPE_RULE + MIXED_LINE_RULE +
    "first_pass 是一审结论，仅供参考，可推翻\n"
    "给出 confidence_tier（certain|probable|unsure）与证据行号。\n"
    "每个输入单元必须输出一条、review_id 原样返回\n"
    "只输出 JSON：{\"results\":[{\"review_id\":\"FR-...\",\"decision\":\"keep|reclassify|unsure\","
    "\"final_content_type\":null,\"confidence_tier\":\"certain|probable|unsure\","
    "\"reason\":\"一句话\",\"evidence_lines\":[行号]}]}"
)

GUARD_SYSTEM_PROMPT = (
    "你是医学相关语料质检员。输入单元当前被规则判为'非医学正文',类型（示例：exercise/references/heading）。"
    "请判断该单元是否属于本书正文论述（章节叙述、机制解释、病例、操作步骤等），而非标题/目录/导航/练习/参考文献等结构件。\n"
    "- keep：保留当前分类；"
    "- body： 更改分类为body。\n"
    "confidence_tier 三档：certain（证据充分，有明确结构标记/关键词）/ probable（可靠语义推断）/ unsure（不确定/两类证据冲突）。\n"
    "每个输入单元必须输出一条、review_id 原样返回\n"
    "只输出 JSON：{\"results\":[{\"review_id\":\"GR-...\",\"decision\":\"body|keep\","
    "\"confidence_tier\":\"certain|probable|unsure\",\"reason\":\"一句话\","
    "\"evidence_lines\":[行号]}]}"
)

STAGE_PROMPTS = {
    "review_body": UNIT_SYSTEM_PROMPT,
    "review_unknown": RANGE_SYSTEM_PROMPT,
    "review_final": FINAL_SYSTEM_PROMPT,
    "review_guard": GUARD_SYSTEM_PROMPT,
}


def prompt_for(stage: str) -> str:
    if stage not in STAGE_PROMPTS:
        raise LLMError(f"未知审核阶段: {stage}")
    return STAGE_PROMPTS[stage]


def _json_object(text: str) -> dict[str, Any]:
    """从模型输出提取 JSON 对象；失败返回空 dict（由调用方降级 unsure）。"""
    try:
        obj = json.loads(text)
    except json.JSONDecodeError:
        start, end = text.find("{"), text.rfind("}")
        if start == -1 or end <= start:
            return {}
        try:
            obj = json.loads(text[start:end + 1])
        except json.JSONDecodeError:
            return {}
    return obj if isinstance(obj, dict) else {}


def payload_for(packet: Row) -> str:
    """送审包 → 模型输入（只带必要字段，避免上下文被误判为判定区间）。"""
    units = []
    for unit in packet.get("units") or []:
        item = {key: unit.get(key) for key in
                ("review_id", "line_start", "line_end", "content",
                 "context_before", "context_after")}
        if unit.get("unknown_lines"):
            item["content_numbered"] = unit.get("content_numbered")
        if unit.get("current_content_type"):
            item["current_content_type"] = unit["current_content_type"]
        if unit.get("first_pass"):
            item["first_pass"] = unit["first_pass"]
        units.append(item)
    return json.dumps({"units": units}, ensure_ascii=False)


def _content_types() -> set[str]:
    """content_type 合法取值（唯一事实源：field_contract → rag_config 枚举）。"""
    from tools.corpus.field_contract import enum_values

    return set(enum_values("content_type"))


def _tier(value: Any, decision: str) -> str:
    """约束三档：unsure 决策强制 unsure；缺失/非法按 unsure 处理。"""
    tier = str(value or "").strip().lower()
    if decision == "unsure":
        return "unsure"
    return tier if tier in TIERS else "unsure"


def _unknown_lines(unit: Row) -> list[int]:
    """窗口内的 unknown 行号（缺省视为整个区间）。"""
    lines = unit.get("unknown_lines")
    if not lines:
        return list(range(int(unit["line_start"]), int(unit["line_end"]) + 1))
    return sorted({int(n) for n in lines})


def _group_runs(lines: Iterable[int]) -> list[tuple[int, int]]:
    """连续行号分组 → [(start, end)]。"""
    ranges: list[tuple[int, int]] = []
    for number in sorted(set(lines)):
        if ranges and ranges[-1][1] + 1 == number:
            ranges[-1] = (ranges[-1][0], number)
        else:
            ranges.append((number, number))
    return ranges


def _normalize_segments(segments: Any, window_start: int,
                        window_end: int) -> tuple[list[Row], int]:
    """校验区间分类输出：越界/非法类型/重叠一律丢弃并计数（不整窗失败）。"""
    allowed = _content_types() - UNKNOWN_FORBIDDEN_TARGETS
    kept: list[Row] = []
    taken: list[tuple[int, int]] = []
    rejected = 0
    for item in segments or []:
        try:
            start, end = int(item["line_start"]), int(item["line_end"])
        except (KeyError, TypeError, ValueError):
            rejected += 1
            continue
        target = str(item.get("content_type") or "").strip().lower()
        overlap = any(start <= b_end and end >= b_start for b_start, b_end in taken)
        if (start > end or start < window_start or end > window_end
                or target not in allowed or overlap):
            rejected += 1
            continue
        taken.append((start, end))
        kept.append({"line_start": start, "line_end": end, "content_type": target,
                     "confidence_tier": _tier(item.get("confidence_tier"), "reclassify"),
                     "reason": str(item.get("reason") or "")[:300]})
    kept.sort(key=lambda seg: seg["line_start"])
    return kept, rejected


def parse_batch_response(text: str, packet: Row) -> dict[str, Row]:
    """解析批处理输出 → {review_id: {decision, final_content_type, tier, reason, evidence}}。

    未覆盖或非法的单元按 `unsure` 降级（不伪造 certain）。
    区间分类（review_unknown）返回 `segments`，其余返回 `results`。
    """
    obj = _json_object(text)
    units = {str(u["review_id"]): u for u in packet.get("units") or []}
    verdicts: dict[str, Row] = {rid: {"decision": "unsure", "final_content_type": None,
                                      "confidence_tier": "unsure",
                                      "reason": "eval_error: 模型未给出结论",
                                      "evidence_lines": [int(u["line_start"])]}
                                for rid, u in units.items()}
    stage = str(packet.get("stage"))
    segments = obj.get("segments") if stage == "review_unknown" else None
    if segments is not None:
        # 区间分类：一个窗口可切多段；用窗口内首个 review_id 承载
        rid = next(iter(units), "")
        if not rid:
            return verdicts
        window_start = min(int(u["line_start"]) for u in units.values())
        window_end = max(int(u["line_end"]) for u in units.values())
        kept, rejected = _normalize_segments(segments, window_start, window_end)
        verdicts[rid] = {"decision": "unsure", "final_content_type": None,
                         "confidence_tier": "unsure",
                         "reason": f"eval_error: 未产出区间（丢弃 {rejected} 条）",
                         "evidence_lines": [int(units[rid]["line_start"])],
                         "segments": kept, "rejected": rejected}
        return verdicts

    for item in obj.get("results") or []:
        rid = str(item.get("review_id") or "")
        if rid not in units:
            continue
        decision = str(item.get("decision") or "").strip().lower()
        tier = _tier(item.get("confidence_tier"), decision)
        final = item.get("final_content_type")
        final = str(final).strip().lower() if final else None
        if stage == "review_guard":
            # ④ 的判定词表是 body / keep：body=改回正文，keep=确认非正文
            if decision == "body":
                decision, final = "reclassify", "body"
            elif decision == "keep":
                final = None
            else:
                decision, tier, final = "unsure", "unsure", None
        elif decision not in VERDICTS:
            verdicts[rid] = {"decision": "unsure", "final_content_type": None,
                             "confidence_tier": "unsure",
                             "reason": f"eval_error: 非法 decision={decision!r}",
                             "evidence_lines": [int(units[rid]["line_start"])]}
            continue
        if decision == "reclassify" and final == NEED_HUMAN:
            verdicts[rid] = {"decision": "unsure", "final_content_type": None,
                             "confidence_tier": "unsure",
                             "reason": "eval_error: need_human 只能由 ⑤ 合成写入",
                             "evidence_lines": [int(units[rid]["line_start"])]}
            continue
        if decision == "reclassify" and final and final not in _content_types():
            verdicts[rid] = {"decision": "unsure", "final_content_type": None,
                             "confidence_tier": "unsure",
                             "reason": f"eval_error: 非法 final_content_type={final!r}",
                             "evidence_lines": [int(units[rid]["line_start"])]}
            continue
        if decision == "reclassify" and not final:
            decision, tier, final = "unsure", "unsure", None
        if decision != "reclassify":
            final = None
        reason = str(item.get("reason") or "")
        if stage == "review_body" and final in {"boilerplate", "heading"}:
            conflict = _list_context(packet, units[rid])
            if conflict:
                reason = f"{conflict}与初审 {final}/{tier} 冲突，交终审。{reason}"
                decision, tier, final = "unsure", "unsure", None
        evidence = item.get("evidence_lines")
        start, end = int(units[rid]["line_start"]), int(units[rid]["line_end"])
        if not isinstance(evidence, list) or not evidence:
            evidence = [start]
        evidence = [int(n) for n in evidence if isinstance(n, int) and start <= n <= end] or [start]
        verdicts[rid] = {"decision": decision, "final_content_type": final,
                         "confidence_tier": tier,
                         "reason": reason[:300],
                         "evidence_lines": evidence}
    return verdicts


def ledger_rows(packet: Row, verdicts: dict[str, Row]) -> list[Row]:
    """解析结果 → 台账行（`review_id` 沿用送审 id，保证同区间幂等）。"""
    stage = str(packet["stage"])
    rows: list[Row] = []
    for unit in packet.get("units") or []:
        rid = str(unit["review_id"])
        verdict = verdicts.get(rid) or {"decision": "unsure", "final_content_type": None,
                                        "confidence_tier": "unsure",
                                        "reason": "eval_error: 缺结论",
                                        "evidence_lines": [int(unit["line_start"])]}
        if verdict.get("segments") is not None:
            rows.extend(_unknown_rows(packet, unit, verdict["segments"]))
            continue
        rows.append(_row(packet, unit, verdict))
    return rows


def _unknown_rows(packet: Row, unit: Row, segments: list[Row]) -> list[Row]:
    """②-1 台账行：segment 只覆盖其命中的 unknown 行；未覆盖行按连续段补 `unsure`。

    补出的行 `final_content_type=None`、`confidence_tier="unsure"`，由 `select_unsure`
    自动送入 ③（0012 覆盖漏洞修复）。
    """
    corpus_id = str(packet["corpus_id"])
    unknown = set(_unknown_lines(unit))
    covered: set[int] = set()
    out: list[Row] = []
    for seg in segments:
        start, end = int(seg["line_start"]), int(seg["line_end"])
        hits = [n for n in range(start, end + 1) if n in unknown]
        for lo, hi in _group_runs(hits):
            covered.update(range(lo, hi + 1))
            out.append(_row(packet, unit, {
                "decision": "reclassify",
                "final_content_type": seg.get("content_type"),
                "confidence_tier": seg.get("confidence_tier") or "unsure",
                "reason": seg.get("reason") or "",
                "evidence_lines": [lo]},
                line_start=lo, line_end=hi,
                review_id=make_review_id(corpus_id, lo, hi, "review_unknown")))
    for lo, hi in _group_runs(unknown - covered):
        out.append(_row(packet, unit, {
            "decision": "unsure", "final_content_type": None,
            "confidence_tier": "unsure",
            "reason": "eval_error: 窗口未覆盖",
            "evidence_lines": [lo]},
            line_start=lo, line_end=hi,
            review_id=make_review_id(corpus_id, lo, hi, "review_unknown")))
    return out


def _row(packet: Row, unit: Row, verdict: Row, *, line_start: int | None = None,
         line_end: int | None = None, review_id: str | None = None) -> Row:
    stage = str(packet["stage"])
    final = verdict.get("final_content_type")
    upstream = None
    if stage == "review_final":
        # 指向被覆盖的一审行（review_unknown / review_body），形成「二审 → 一审」链
        upstream = unit.get("upstream_ledger_sha256") or None
    row = {
        "review_id": review_id or str(unit["review_id"]),
        "corpus_id": packet["corpus_id"],
        "stage": stage,
        "sample_kind": packet.get("sample_kind") if stage == "review_body" else None,
        "line_start": int(unit["line_start"]) if line_start is None else line_start,
        "line_end": int(unit["line_end"]) if line_end is None else line_end,
        "initial_content_type": str(unit.get("initial_content_type")
                                    or unit.get("current_content_type")
                                    or packet.get("initial_content_type") or "body"),
        "final_content_type": final,
        "confidence_tier": verdict.get("confidence_tier") or "unsure",
        "reason": str(verdict.get("reason") or "")[:300] or "模型未说明理由",
        "evidence_lines": list(verdict.get("evidence_lines") or [int(unit["line_start"])]),
        "input_sha256": packet["input_sha256"], "blocks_sha256": packet["blocks_sha256"],
        "upstream_ledger_sha256": upstream,
    }
    return seal(row)


CALL_FAILURE_PREFIX = "eval_error: LLM调用失败"


def _failed_rows(packet: Row, message: str) -> list[Row]:
    """调用失败整包降级：用可识别前缀留痕（供 qa 统计 failed）。

    - unknown 阶段仍按 unknown 行连续段全覆盖，保证窗口不因失败而丢行；
    - 其余阶段每单元一条 `unsure`。
    """
    reason = f"{CALL_FAILURE_PREFIX}（{message[:80]}）" if message else CALL_FAILURE_PREFIX
    rows: list[Row] = []
    for unit in packet.get("units") or []:
        if str(packet.get("stage")) == "review_unknown":
            for lo, hi in _group_runs(_unknown_lines(unit)):
                rows.append(_row(packet, unit, {
                    "decision": "unsure", "final_content_type": None,
                    "confidence_tier": "unsure", "reason": reason,
                    "evidence_lines": [lo]},
                    line_start=lo, line_end=hi,
                    review_id=make_review_id(str(packet["corpus_id"]), lo, hi,
                                             "review_unknown")))
            continue
        rows.append(_row(packet, unit, {
            "decision": "unsure", "final_content_type": None,
            "confidence_tier": "unsure", "reason": reason,
            "evidence_lines": [int(unit["line_start"])]}))
    return rows


def run_stage(stage: str, packets: Iterable[Row], *, slot: str | None = None,
              complete: Callable[..., str] | None = None,
              workers: int = 1) -> tuple[list[Row], dict[str, int]]:
    """逐包调用模型并产出台账行；失败包整包降级 `unsure`。

    `workers > 1` 时线程池并发（默认 1 = 串行）。并发只改变耗时：结果按输入包顺序
    归并，行序与统计与串行完全一致；HTTP 调用本身无共享状态（每次 `chat` 独立请求）。
    """
    caller = complete or chat
    use_slot = slot or ("llm_final" if stage == "review_final" else "llm")
    system = prompt_for(stage)
    batch = list(packets)
    started = time.monotonic()

    def work(packet: Row) -> tuple[list[Row], bool]:
        prompt = system
        if stage in ("review_body", "review_final") and any(
                _list_context(packet, u) for u in packet["units"]):
            prompt += LIST_RULE
        messages = [{"role": "system", "content": prompt},
                    {"role": "user", "content": payload_for(packet)}]
        try:
            raw = caller(messages, slot=use_slot)
        except LLMError as exc:
            return _failed_rows(packet, str(exc)), True
        return ledger_rows(packet, parse_batch_response(raw, packet)), False

    if workers > 1 and len(batch) > 1:
        with ThreadPoolExecutor(max_workers=min(workers, len(batch))) as pool:
            produced_pairs = list(pool.map(work, batch))
    else:
        produced_pairs = [work(packet) for packet in batch]

    rows: list[Row] = []
    stats = {"packets": len(batch), "units": 0, "unsure": 0, "failed": 0}
    stats["elapsed_s"] = round(time.monotonic() - started, 2)
    for produced, failed in produced_pairs:
        stats["failed"] += int(failed)
        stats["units"] += len(produced)
        stats["unsure"] += sum(row["confidence_tier"] == "unsure" for row in produced)
        # 行哈希在 hashchain.seal_ledger 按基准重算。此处去掉，避免把生成时的哈希写进文件后再被改掉。
        rows.extend({k: v for k, v in row.items() if k != "ledger_sha256"} for row in produced)
    return rows, stats
