"""写完一本后检查摘要：遗漏、超长、哈希、照抄、抽查。"""
from __future__ import annotations

from tools.vector.abstract import EMPTY_MATERIAL_ABSTRACT, wiki_abstract_config
from tools.wiki.abstract import _digest, _input_text, _plan_for
from tools.wiki.store import WikiStore

# 文献结构标题，中文摘要里本来就不会出现
_STRUCT = frozenset(
    {
        "abstract",
        "introduction",
        "methods",
        "method",
        "results",
        "discussion",
        "conclusion",
        "conclusions",
        "references",
        "acknowledgements",
        "acknowledgment",
        "摘要",
        "正文",
        "引言",
        "方法",
        "结果",
        "讨论",
        "结论",
        "参考文献",
    }
)


def inspect_units(store: WikiStore, rows: list[dict]) -> dict:
    """对一篇已填三字段的 unit 列表做结构检查 + 轻量偏题启发式。"""
    max_chars = int(wiki_abstract_config()["max_chars"])
    errors: list[str] = []
    warns: list[str] = []
    samples: list[dict] = []
    generated = []
    for unit in rows:
        uid = str(unit.get("unit_id") or "")
        plan = _plan_for(store, unit)
        src = str(unit.get("abstract_source") or "")
        text = str(unit.get("unit_abstract") or "")
        empty_material = src == "extracted" and text == EMPTY_MATERIAL_ABSTRACT
        if plan.source == "generated":
            payload = _input_text(store, unit, plan)
            if not payload.strip() or empty_material:
                if not empty_material:
                    errors.append(f"{uid} 空材料未写固定句")
                continue
            generated.append(unit)
            if src != "generated" or not text.strip():
                errors.append(f"{uid} 计划 generated 但摘要空")
                continue
            if len(text) > max_chars:
                errors.append(f"{uid} 超长 {len(text)}>{max_chars}")
            if unit.get("content_hash") != _digest(text):
                errors.append(f"{uid} content_hash 与摘要不符")
            if text.startswith("摘要："):
                warns.append(f"{uid} 残留前缀")
            if len(payload) > 400 and text == payload[: len(text)]:
                warns.append(f"{uid} 疑似照抄原文前 {len(text)} 字")
            title = str(unit.get("unit_title") or "").strip()
            if _title_missing(title, text):
                warns.append(f"{uid} 标题要点未进摘要「{title}」")
        elif plan.source == "extracted":
            if plan.input_kind == "empty_material":
                if not empty_material:
                    errors.append(f"{uid} 空材料未写固定句")
            elif src != "extracted" or not text.strip():
                errors.append(f"{uid} 计划 extracted 但目录空")
        elif text.strip():
            warns.append(f"{uid} 计划 none 却有摘要")
    # 抽查：一篇最多 2 条 generated（一叶一干）
    leaf = next((u for u in generated if not u.get("child_unit_ids")), None)
    trunk = next((u for u in generated if u.get("child_unit_ids")), None)
    for unit in (leaf, trunk):
        if unit is None:
            continue
        samples.append(
            {
                "unit_id": unit.get("unit_id"),
                "unit_level": unit.get("unit_level"),
                "unit_title": unit.get("unit_title"),
                "unit_abstract": unit.get("unit_abstract"),
            }
        )
    return {
        "errors": errors,
        "warns": warns,
        "samples": samples,
        "n_generated": len(generated),
        "n_units": len(rows),
    }


def _title_missing(title: str, abstract: str) -> bool:
    """中文标题抽连续 2 字；英文抽 ≥4 字母词。结构标题跳过。"""
    if not title or title.casefold() in _STRUCT:
        return False
    words = [w for w in title.replace("/", " ").replace("-", " ").split() if w]
    en = [w.casefold() for w in words if w.isascii() and w.isalpha() and len(w) >= 4]
    if en:
        # 文献节标题多为英文，摘要固定中文，不做字面匹配
        return False
    cjk = [title[i : i + 2] for i in range(len(title) - 1) if "\u4e00" <= title[i] <= "\u9fff"]
    cjk = [g for g in cjk if g not in ("本文", "研究", "患者", "相关")]
    if not cjk:
        return False
    return not any(g in abstract for g in cjk)


def format_inspect(cid: str, report: dict) -> str:
    n_err = len(report["errors"])
    n_warn = len(report["warns"])
    tag = "ERROR" if n_err else ("WARN" if n_warn else "ok")
    line = (
        f"  inspect  {cid}  {tag}  "
        f"generated={report['n_generated']} errors={n_err} warns={n_warn}"
    )
    extra = report["errors"][:3] + report["warns"][:3]
    if extra:
        line += "\n    " + " | ".join(extra)
    return line
