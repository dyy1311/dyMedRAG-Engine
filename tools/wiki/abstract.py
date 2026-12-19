"""按 plan_abstract 写 unit 摘要三字段。"""
from __future__ import annotations

import hashlib
import json
import os
import threading
from collections import defaultdict
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from tools.vector.abstract import (
    EMPTY_MATERIAL_ABSTRACT,
    WIKI_LLM_SLOT,
    AbstractRequest,
    extracted_document_catalog,
    generate_abstract,
    is_empty_echo_abstract,
    plan_abstract,
    wiki_abstract_config,
)
from tools.vector.scope import read_jsonl
from tools.vector.structure import retrieval_text
from tools.wiki.store import WikiError, WikiStore


def _system_prompt() -> str:
    """wiki 树节点摘要：只写该章/节覆盖的内容，上限跟配置走。"""
    n = int(wiki_abstract_config()["max_chars"])
    return (
        "你在为医学 wiki 树写章节节点摘要。"
        "这棵树按教材或文献的目录组织：书 → 章 → 节 → 小节。"
        "用户消息是当前节点已经选定的材料（本节点正文、该节点下的子孙正文，"
        "或子节点已写成的短摘要），不是整本书，也不是检索命中的原文切片。\n"
        "目标：用简体中文提炼该章/节在讲什么，供目录浏览和检索挂链时一眼看清"
        "这一节点覆盖的医学教材或文献内容。写知识范围与要点，不写临床处置。\n"
        "写法：\n"
        f"1. 只依据用户消息，不补充材料之外的机制、试验或结论。\n"
        f"2. 全文不超过 {n} 个字符（含标点）；只输出摘要正文，"
        "不要标题、前后缀（如「摘要：」）、引号、条目编号或 Markdown。\n"
        "3. 教材节点：概括该节讲授的结构、生理/病理机制或核心概念。"
        "文献节点：概括研究对象、主要发现或论点；即使原文带论文「摘要」段，"
        "也要重新压缩，禁止整段照抄。\n"
        "4. 语气中性、百科式，一两句说完；优先覆盖主题、关键事实与论述边界，"
        "不要背景铺垫，不要参考文献列表。\n"
        "5. 禁止给出诊断结论、鉴别诊断、用药剂量、手术步骤或其他可执行医嘱；"
        "禁止针对具体患者下判断或给出「应当如何治疗」的指令。"
    )


def abstract_prompt(text: str) -> list[dict[str, str]]:
    """云端摘要请求：只含节点正文，不含槽位字段。"""
    return [
        {"role": "system", "content": _system_prompt()},
        {"role": "user", "content": text},
    ]


def _digest(text: str) -> str:
    if not text:
        return ""
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _texts_joined(store: WikiStore, text_ids: list[str]) -> str:
    rows = []
    for tid in text_ids:
        rows.append(store.text(tid))
    rows.sort(key=lambda r: int(r.get("chunk_index") or 0))
    return "\n".join(retrieval_text(r) for r in rows)


def _extracted_catalog(store: WikiStore, unit: dict) -> str:
    children = [store.unit(cid) for cid in unit.get("child_unit_ids") or []]
    return extracted_document_catalog(unit, children)


def _input_text(store: WikiStore, unit: dict, plan) -> str:
    if plan.input_kind in ("none", "empty_material"):
        return ""
    if plan.input_kind == "title_list":
        return _extracted_catalog(store, unit)
    if plan.input_kind == "own_body":
        return _texts_joined(store, store.own_member_ids(unit))
    if plan.input_kind == "descendant_text":
        return _texts_joined(store, list(unit.get("member_text_ids") or []))
    if plan.input_kind == "child_abstracts":
        cap = plan.input_cap or int(wiki_abstract_config()["child_abstract_max"])
        parts = []
        for cid in list(unit.get("child_unit_ids") or [])[:cap]:
            child = store.unit(cid)
            title = str(child.get("unit_title") or "")
            abs_ = str(child.get("unit_abstract") or "")
            parts.append(f"{title}\n{abs_}".strip())
        return "\n".join(p for p in parts if p)
    return ""


def _plan_for(store: WikiStore, unit: dict):
    own = store.own_member_ids(unit)
    members = list(unit.get("member_text_ids") or [])
    chars = 0
    for tid in members:
        row = store._texts.get(tid)
        if row:
            chars += len(str(row.get("text") or ""))
    return plan_abstract(
        unit_level_name=str(unit.get("unit_level_name") or ""),
        has_children=bool(unit.get("child_unit_ids")),
        has_own_text=bool(own),
        descendant_chars=chars,
    )


def _apply_fields(unit: dict, *, abstract: str, source: str) -> dict:
    unit["unit_abstract"] = abstract
    unit["abstract_source"] = source
    unit["content_hash"] = _digest(abstract)
    return unit


def _write_units(path: Path, rows: list[dict]) -> None:
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(
        "".join(json.dumps(row, ensure_ascii=False) + "\n" for row in rows),
        encoding="utf-8",
    )
    tmp.replace(path)


def wiki_ckpt_path(unit_path: Path) -> Path:
    """同篇 unit jsonl 旁的断点临时文件。成功落盘后删除。"""
    return Path(str(unit_path) + ".wiki_ckpt")


def _material_sha256(unit: dict, kind: str, payload: str) -> str:
    """同一节点重切后编号可能不变，按实际参与摘要的材料判断是否可复用。"""
    parts = [unit.get("corpus_id"), unit.get("unit_id"), unit.get("unit_title"),
             unit.get("layer"), kind, _system_prompt(), payload]
    return _digest(json.dumps(parts, ensure_ascii=False, separators=(",", ":")))


def _load_ckpt(path: Path) -> dict[str, dict]:
    """逐行解码。强退可能截在一个 UTF-8 字符中间，保留此前的完整行。"""
    out: dict[str, dict] = {}
    if path.is_file():
        with path.open("rb") as f:
            for line in f:
                try:
                    row = json.loads(line)
                except (json.JSONDecodeError, UnicodeDecodeError):
                    continue
                if isinstance(row, dict) and row.get("unit_id"):
                    out[str(row["unit_id"])] = row
    return out


def _append_ckpt(path: Path, unit: dict, material_sha256: str, lock: threading.Lock) -> None:
    row = {key: unit[key] for key in ("unit_id", "unit_abstract", "abstract_source", "content_hash")}
    row["material_sha256"] = material_sha256
    line = (json.dumps(row, ensure_ascii=False) + "\n").encode("utf-8")
    with lock, path.open("a+b") as f:
        if f.tell():
            f.seek(-1, os.SEEK_END)
            if f.read(1) != b"\n":
                f.write(b"\n")
        f.write(line)
        f.flush()
        os.fsync(f.fileno())


def _drop_ckpt(path: Path) -> None:
    path.unlink(missing_ok=True)


def split_workers(n_docs: int, workers: int) -> tuple[int, int]:
    """多篇=文档级，单篇=同层节点级；两层不叠。对齐 build_embed。"""
    n = max(1, int(workers))
    if n_docs > 1:
        return n, 1
    return 1, n


def _fill_unit(
    store: WikiStore,
    unit: dict,
    cid: str,
    call_llm: Callable[[str], str] | None,
    force: bool = False,
    saved: dict[str, dict] | None = None,
    on_filled: Callable[[dict, str], None] | None = None,
) -> None:
    plan = _plan_for(store, unit)
    if plan.source == "none":
        _apply_fields(unit, abstract="", source="none")
        return
    if plan.source == "extracted":
        if plan.input_kind == "title_list":
            text = _extracted_catalog(store, unit)
            _apply_fields(unit, abstract=text, source="extracted")
        else:
            _apply_fields(unit, abstract=EMPTY_MATERIAL_ABSTRACT, source="extracted")
        return
    payload = _input_text(store, unit, plan)
    if not payload.strip():
        # 有子无正文且输入空：不 call_llm，不把拒写当 generated
        _apply_fields(unit, abstract=EMPTY_MATERIAL_ABSTRACT, source="extracted")
        return
    # 父节点必须等下层完成再核对，子摘要本身也可能是输入材料。
    cached = (saved or {}).get(str(unit["unit_id"]))
    material = _material_sha256(unit, plan.input_kind, payload) if on_filled else ""
    if cached:
        abstract = cached.get("unit_abstract")
        if (cached.get("material_sha256") == material and cached.get("abstract_source") == "generated"
                and isinstance(abstract, str) and abstract.strip()
                and cached.get("content_hash") == _digest(abstract)
                and not is_empty_echo_abstract(abstract)):
            _apply_fields(unit, abstract=abstract, source="generated")
            return
    current = str(unit.get("unit_abstract") or "")
    if (
        not force
        and not cached
        and current
        and unit.get("content_hash") == _digest(current)
        and unit.get("abstract_source") == "generated"
        and not is_empty_echo_abstract(current)
    ):
        return
    if call_llm is None:
        # dry-run：只报 generated，不把槽降成 none、不调模型
        unit["abstract_source"] = "generated"
        return
    result = generate_abstract(
        AbstractRequest(
            corpus_id=cid,
            unit_id=str(unit["unit_id"]),
            unit_title=str(unit.get("unit_title") or ""),
            leaf_text=payload,
            layer=str(unit.get("layer") or ""),
        ),
        call_llm=call_llm,
    )
    _apply_fields(unit, abstract=result.unit_abstract, source=result.abstract_source)
    if on_filled and result.abstract_source == "generated":
        on_filled(unit, material)


def _run_wave(
    store: WikiStore,
    units: list[dict],
    cid: str,
    call_llm: Callable[[str], str] | None,
    workers: int,
    force: bool = False,
    saved: dict[str, dict] | None = None,
    on_filled: Callable[[dict, str], None] | None = None,
) -> None:
    if not units:
        return

    def work(unit: dict) -> None:
        _fill_unit(
            store,
            unit,
            cid,
            call_llm,
            force=force,
            saved=saved,
            on_filled=on_filled,
        )

    if workers > 1 and len(units) > 1:
        with ThreadPoolExecutor(max_workers=min(workers, len(units))) as pool:
            list(pool.map(work, units))
    else:
        for unit in units:
            work(unit)


def _build_one(
    repo: Path,
    corpus_id: str,
    *,
    apply: bool,
    call_llm: Callable[[str], str] | None,
    node_workers: int,
    force: bool = False,
) -> list[dict]:
    """一篇独立 store，先高 unit_level 后低（叶→干）。同层可并发。"""
    store = WikiStore(repo)
    store.ensure_corpus(corpus_id)
    rec = store._by_cid.get(corpus_id)
    if rec is None:
        raise WikiError(f"vector/manifest 无 {corpus_id}")
    path = Path(repo) / "vector" / str(rec["unit_path"])
    ckpt = wiki_ckpt_path(path)
    rows = [
        u for u in store._units.values() if str(u.get("corpus_id") or "") == corpus_id
    ]
    saved = _load_ckpt(ckpt) if apply else {}
    lock = threading.Lock()

    def on_filled(unit: dict, material_sha256: str) -> None:
        _append_ckpt(ckpt, unit, material_sha256, lock)

    by_level: dict[int, list[dict]] = defaultdict(list)
    for unit in rows:
        by_level[int(unit.get("unit_level") or 0)].append(unit)
    try:
        for level in sorted(by_level, reverse=True):
            wave = by_level[level]
            wave.sort(key=lambda r: str(r.get("unit_id") or ""))
            _run_wave(
                store,
                wave,
                corpus_id,
                call_llm,
                node_workers,
                force=force,
                saved=saved,
                on_filled=on_filled if apply else None,
            )
        if apply:
            original = read_jsonl(path)
            updated = {u["unit_id"]: u for u in rows}
            written = []
            for row in original:
                uid = row.get("unit_id")
                written.append(updated.get(uid, row) if uid else row)
            # 原子替换也会改变文件身份。相同目录保留原件，避免让定位库失效。
            if written != original:
                _write_units(path, written)
            _drop_ckpt(ckpt)
    except Exception as exc:
        if apply and ckpt.is_file():
            raise WikiError(f"{exc}; ckpt={ckpt}") from exc
        raise
    rows.sort(key=lambda r: (-int(r.get("unit_level") or 0), str(r.get("unit_id") or "")))
    return rows


def run_jobs(
    repo: Path,
    corpus_ids: list[str],
    *,
    apply: bool,
    call_llm: Callable[[str], str] | None = None,
    workers: int = 1,
    force: bool = False,
    on_book: Callable[[str, list[dict]], None] | None = None,
) -> list[tuple[str, str, list[dict], str | None]]:
    """文档级并发。返回 (ok|fail, corpus_id, rows, err)。"""
    doc_workers, node_workers = split_workers(len(corpus_ids), workers)

    def work(cid: str) -> tuple[str, str, list[dict], str | None]:
        try:
            rows = _build_one(
                repo,
                cid,
                apply=apply,
                call_llm=call_llm,
                node_workers=node_workers,
                force=force,
            )
            if on_book is not None:
                on_book(cid, rows)
            return ("ok", cid, rows, None)
        except Exception as exc:  # noqa: BLE001 — CLI 汇总
            return ("fail", cid, [], str(exc))

    if doc_workers > 1 and len(corpus_ids) > 1:
        with ThreadPoolExecutor(max_workers=min(doc_workers, len(corpus_ids))) as pool:
            return list(pool.map(work, corpus_ids))
    return [work(cid) for cid in corpus_ids]


def build_abstracts(
    repo: Path,
    *,
    corpus_ids: list[str],
    apply: bool,
    call_llm: Callable[[str], str] | None = None,
    workers: int = 1,
    force: bool = False,
) -> list[dict]:
    """先叶后干。extracted 不调 LLM。返回范围内全部 unit（已填三字段）。"""
    produced = run_jobs(
        repo,
        corpus_ids,
        apply=apply,
        call_llm=call_llm,
        workers=workers,
        force=force,
    )
    fails = [(cid, err) for status, cid, _, err in produced if status == "fail"]
    if fails:
        detail = "; ".join(f"{cid}: {err}" for cid, err in fails)
        raise WikiError(detail)
    out: list[dict] = []
    for _, _, rows, _ in produced:
        out.extend(rows)
    return out


def default_call_llm(text: str, *, repo: Path | None = None) -> str:
    """仅生成节点解析目标仓库的 Wiki 槽，保留长材料的原有超时。"""
    from tools.runtime.llm import complete

    return complete(abstract_prompt(text), slot=WIKI_LLM_SLOT, repo=repo, timeout=240)


def _repair_echo_row(row: dict) -> bool:
    """命中拒写回声则改三字段。空叶变 none；其余写固定句 extracted。"""
    if not is_empty_echo_abstract(str(row.get("unit_abstract") or "")):
        return False
    has_children = bool(row.get("child_unit_ids"))
    has_members = bool(row.get("member_text_ids"))
    if not has_children and not has_members:
        _apply_fields(row, abstract="", source="none")
        return True
    _apply_fields(row, abstract=EMPTY_MATERIAL_ABSTRACT, source="extracted")
    return True


def repair_empty_echo_abstracts(repo: Path, *, apply: bool) -> list[dict]:
    """扫 vector/unit jsonl，替换 LLM 拒写回声。只写 unit 文件。"""
    root = Path(repo) / "vector" / "unit"
    if not root.is_dir():
        return []
    reports: list[dict] = []
    for path in sorted(root.rglob("*.jsonl")):
        raw = path.read_text(encoding="utf-8")
        rows = []
        hits = []
        changed = False
        for line in raw.splitlines():
            if not line.strip():
                continue
            row = json.loads(line)
            if _repair_echo_row(row):
                changed = True
                hits.append(
                    {
                        "unit_id": row.get("unit_id"),
                        "corpus_id": row.get("corpus_id"),
                        "abstract_source": row.get("abstract_source"),
                        "unit_abstract": row.get("unit_abstract"),
                    }
                )
            rows.append(row)
        if not hits:
            continue
        if apply and changed:
            _write_units(path, rows)
        reports.append(
            {
                "path": str(path.relative_to(repo)),
                "corpus_id": hits[0].get("corpus_id"),
                "n": len(hits),
                "hits": hits,
            }
        )
    return reports
