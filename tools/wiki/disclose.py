"""按层 / 按父节点披露节点摘要。默认不带正文。"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from tools.corpus.label.disease_matching import (  # noqa: E402
    DISEASE_ORDER,
    DISEASE_TERMS_DEF,
)
from tools.wiki.store import WikiError, WikiStore  # noqa: E402

# catalog/disclose 虚拟覆盖前缀；不写进 vector/unit
SPECTRUM_PREFIX = "wiki:spectrum:"
_BOOK_LAYERS = {"L1", "L4"}
_LIT_LAYERS = {"L5", "L6"}


def _has_han(text: str) -> bool:
    return any("\u4e00" <= ch <= "\u9fff" for ch in text)


def spectrum_zh(key: str) -> str:
    """中文标题：DISEASE_TERMS_DEF[key]['extra'] 里第一个含汉字的词。"""
    extra = DISEASE_TERMS_DEF[key].get("extra") or []
    for term in extra:
        word = str(term)
        if _has_han(word):
            return word
    raise WikiError(f"{key} 的 extra 无汉字标题")


def _view(unit: dict, *, with_children: bool = False, store: WikiStore | None = None) -> dict:
    """披露投影。document 根标题用 unit_title 或 work_title；摘要缺则空串，不丢字段。

    with_children=True 仅 catalog 打开：L1/L4 书根带 child_unit_ids 章列表，
    并从 unit_abstract 剥掉章名。谱节点 / L5/L6 篇根 children 为空，不在 L0 展开论文。
    """
    row = {
        "unit_id": unit.get("unit_id"),
        "unit_level": unit.get("unit_level"),
        "unit_title": unit.get("unit_title") or unit.get("work_title") or "",
        "unit_abstract": unit.get("unit_abstract") or "",
        "corpus_id": unit.get("corpus_id"),
    }
    if not with_children:
        return row
    if store is None:
        raise WikiError("with_children 需要 store")
    layer = str(unit.get("layer") or "").strip()
    if layer in _BOOK_LAYERS and unit.get("unit_level") == 0:
        children = [_view(store.unit(str(cid))) for cid in (unit.get("child_unit_ids") or [])]
        row["children"] = children
        row["unit_abstract"] = _catalog_book_abstract(unit, children)
        return row
    row["children"] = []
    return row


def _catalog_book_abstract(unit: dict, children: list[dict]) -> str:
    """书根 catalog 摘要：去掉章名粘贴，只留书名/短摘要。"""
    titles = {str(child.get("unit_title") or "").strip() for child in children}
    titles.discard("")
    kept = [
        line.strip()
        for line in str(unit.get("unit_abstract") or "").splitlines()
        if line.strip() and line.strip() not in titles
    ]
    if kept:
        return "\n".join(kept)
    return str(unit.get("unit_title") or unit.get("work_title") or "")


def _cli_text(value: object) -> str:
    """CLI 一行一项：把标题/摘要里的换行压成空格，避免后续行丢 unit_id。"""
    return " ".join(str(value or "").split())


def _spectrum_unit_id(key: str) -> str:
    return f"{SPECTRUM_PREFIX}{key}"


def _overlay_catalog(store: WikiStore, *, with_children: bool = False) -> list[dict]:
    """L0 无 corpus：L1/L4 书根 + L5/L6 按 primary_disease 聚合成虚拟谱节点。"""
    roots = store.units_for(level=0)
    books: list[dict] = []
    buckets: dict[str, dict[str, list[dict]]] = {}
    for unit in roots:
        uid = str(unit.get("unit_id") or "")
        layer = str(unit.get("layer") or "").strip()
        if not layer:
            raise WikiError(f"{uid} 缺 layer")
        if layer in _BOOK_LAYERS:
            books.append(unit)
            continue
        if layer not in _LIT_LAYERS:
            raise WikiError(f"{uid} 未知 layer={layer}")
        key = str(unit.get("primary_disease") or "").strip()
        if not key:
            raise WikiError(f"{uid} 缺 primary_disease")
        if key not in DISEASE_TERMS_DEF:
            raise WikiError(f"{uid} 未知疾病谱 {key}")
        slot = buckets.setdefault(key, {"L5": [], "L6": []})
        slot[layer].append(unit)
    out = [_view(u, with_children=with_children, store=store) for u in books]
    for key in DISEASE_ORDER:
        slot = buckets.get(key)
        if not slot:
            continue
        n5 = len(slot["L5"])
        n6 = len(slot["L6"])
        zh = spectrum_zh(key)
        item = {
            "unit_id": _spectrum_unit_id(key),
            "unit_level": 0,
            "unit_title": zh,
            "unit_abstract": f"{zh}。L5 {n5} 篇，L6 {n6} 篇。",
            "corpus_id": None,
        }
        if with_children:
            item["children"] = []
        out.append(item)
    return out


def _disclose_spectrum(store: WikiStore, key: str) -> list[dict]:
    if key not in DISEASE_TERMS_DEF:
        raise WikiError(f"非法 unit_id={SPECTRUM_PREFIX}{key}")
    papers: list[dict] = []
    for unit in store.units_for(level=0):
        layer = str(unit.get("layer") or "").strip()
        if layer not in _LIT_LAYERS:
            continue
        uid = str(unit.get("unit_id") or "")
        disease = str(unit.get("primary_disease") or "").strip()
        if not disease:
            raise WikiError(f"{uid} 缺 primary_disease")
        if disease == key:
            papers.append(unit)
    if not papers:
        raise WikiError(f"非法 unit_id={SPECTRUM_PREFIX}{key}")
    return [_view(u) for u in papers]


def _disclose_children(store: WikiStore, unit_id: str) -> list[dict]:
    if unit_id.startswith(SPECTRUM_PREFIX):
        key = unit_id[len(SPECTRUM_PREFIX) :]
        if not key:
            raise WikiError(f"非法 unit_id={unit_id}")
        return _disclose_spectrum(store, key)
    parent = store.unit(unit_id)
    return [_view(store.unit(str(cid))) for cid in (parent.get("child_unit_ids") or [])]


def disclose(
    repo: Path,
    *,
    level: int | None = None,
    corpus_id: str | None = None,
    unit_id: str | None = None,
    with_children: bool = False,
) -> list[dict]:
    if unit_id is not None and (level is not None or corpus_id is not None):
        raise WikiError("unit_id 与 level/corpus_id 互斥")
    store = WikiStore(repo)
    if unit_id is not None:
        uid = str(unit_id).strip()
        if not uid:
            raise WikiError("非法 unit_id=")
        return _disclose_children(store, uid)
    if level is None:
        raise WikiError("必须给 level 或 unit_id")
    if level not in (0, 1, 2, 3):
        raise WikiError("level 必须是 0|1|2|3")
    if corpus_id is not None:
        if not any(str(d.get("corpus_id")) == corpus_id for d in store.docs):
            raise WikiError(f"vector/manifest 无 {corpus_id}")
    if level == 0 and corpus_id is None:
        return _overlay_catalog(store, with_children=with_children)
    return [
        _view(u, with_children=with_children, store=store)
        for u in store.units_for(level=level, corpus_id=corpus_id)
    ]


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(description="按层或按父节点披露 wiki 节点摘要。")
    mode = p.add_mutually_exclusive_group(required=True)
    mode.add_argument("--level", type=int, choices=(0, 1, 2, 3))
    mode.add_argument("--unit-id", dest="unit_id")
    p.add_argument("--corpus", default=None)
    p.add_argument("--repo", type=Path, default=None, help=argparse.SUPPRESS)
    return p


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    repo = args.repo or ROOT
    try:
        if args.unit_id:
            if args.corpus is not None:
                raise WikiError("--unit-id 不要带 --corpus")
            rows = disclose(repo, unit_id=args.unit_id)
        else:
            rows = disclose(repo, level=args.level, corpus_id=args.corpus)
    except WikiError as exc:
        print(f"disclose 失败: {exc}", file=sys.stderr)
        return 1
    if args.unit_id:
        print(f"[disclose] unit_id={args.unit_id} n={len(rows)}")
    else:
        print(f"[disclose] level={args.level} n={len(rows)}")
    for row in rows:
        print(
            f"  {row['unit_id']}  L{row['unit_level']}  {_cli_text(row['unit_title'])}  "
            f"{_cli_text(row['unit_abstract'])}"
        )
    return 0


if __name__ == "__main__":
    sys.exit(main())
