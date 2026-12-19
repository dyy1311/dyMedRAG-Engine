"""命中追链：一条 text_id 一条祖先链。干摘要只追该链上的章。"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from tools.retrieval.timing import measure
from tools.vector.structure import retrieval_text  # noqa: E402
from tools.wiki.store import WikiError, WikiStore  # noqa: E402


def hang_k(topk: int, hang_divisor: int) -> int:
    if hang_divisor < 1:
        raise WikiError("hang_divisor 必须 >= 1")
    if topk < 1:
        raise WikiError("topk 必须 >= 1")
    return max(1, topk // hang_divisor)


def wiki_hang_config(repo: Path | None = None) -> tuple[str, int]:
    path = (repo or ROOT) / "rag_config.yaml"
    data = yaml.safe_load(path.read_text(encoding="utf-8"))
    spec = data.get("wiki") or {}
    mode = str(spec.get("hang_mode") or "")
    if mode not in ("mandatory", "autonomous"):
        raise WikiError("rag_config.wiki.hang_mode 必须是 mandatory|autonomous")
    divisor = int(spec["hang_divisor"])
    if divisor < 1:
        raise WikiError("rag_config.wiki.hang_divisor 必须 >= 1")
    return mode, divisor


def _node_view(unit: dict) -> dict:
    return {
        "unit_id": unit.get("unit_id"),
        "unit_level": unit.get("unit_level"),
        "unit_title": unit.get("unit_title") or "",
        "unit_abstract": unit.get("unit_abstract") or "",
    }


def slim_hang_chain(chain: list[dict]) -> list[dict]:
    """召回 hang 投影：每层只留可抄到 wiki_assemble 的 unit_id，不含摘要。"""
    out = []
    for node in chain or []:
        uid = str(node.get("unit_id") or "").strip()
        if not uid:
            continue
        out.append(
            {
                "unit_id": uid,
                "unit_level": node.get("unit_level"),
                "unit_title": str(node.get("unit_title") or ""),
            }
        )
    return out


def format_hang_path(chain: list[dict]) -> str:
    """probe 一行：标题后追加 unit_id。根标题空或与 id 相同时只打 unit_id。"""
    parts = []
    for node in chain or []:
        uid = str(node.get("unit_id") or "").strip()
        title = str(node.get("unit_title") or "").strip()
        if not uid and not title:
            continue
        if not title or title == uid:
            parts.append(uid)
        else:
            parts.append(f"{title} [{uid}]")
    return " > ".join(parts)


def hang(
    repo: Path,
    text_ids: list[str],
    *,
    store: WikiStore | None = None,
    corpus_ids: list[str] | None = None,
) -> list[dict]:
    """按叶分组。同叶多命中合并 texts，不装未点名块。

    store 由 attach_hangs 传入时复用已按 corpus_id 加载的缓存。
    corpus_ids 与 text_ids 对齐；有则按篇加载，禁止每条命中扫全库。
    """
    if not text_ids:
        raise WikiError("text_id 为空")
    if corpus_ids is not None and len(corpus_ids) != len(text_ids):
        raise WikiError("corpus_ids 与 text_ids 条数不一致")
    store = store or WikiStore(repo)
    store.preload_chain(text_ids, locate=corpus_ids is None)
    by_leaf: dict[str, list[str]] = {}
    order: list[str] = []
    for i, tid in enumerate(text_ids):
        cid = corpus_ids[i] if corpus_ids is not None else None
        row = store.text(tid, corpus_id=cid)
        leaf = str(row.get("unit_id") or "")
        if leaf not in by_leaf:
            by_leaf[leaf] = []
            order.append(leaf)
        if tid not in by_leaf[leaf]:
            by_leaf[leaf].append(tid)
    packs = []
    for leaf in order:
        ids = by_leaf[leaf]
        first = store.text(ids[0])
        ancestors = list(first.get("ancestor_unit_ids") or [])
        chain_ids = ancestors + [leaf]
        cid = first["corpus_id"]
        chain = [_node_view(store.unit(uid, corpus_id=cid)) for uid in chain_ids]
        texts = []
        for tid in ids:
            row = store.text(tid)
            texts.append({"text_id": tid, "retrieval_text": retrieval_text(row)})
        packs.append({"chain": chain, "texts": texts})
    return packs


def _copy_scores(pack: dict, hits: list[dict]) -> dict:
    """hang.texts 按 text_id 抄 rrf / rerank，与命中同构，不重算。"""
    by_tid = {str(h.get("text_id") or ""): h for h in hits}
    texts = []
    for row in pack.get("texts") or []:
        item = dict(row)
        src = by_tid.get(str(item.get("text_id") or ""))
        if src is not None:
            if "rrf" in src:
                item["rrf"] = src["rrf"]
            if "rerank" in src:
                item["rerank"] = src["rerank"]
        texts.append(item)
    out = dict(pack)
    out["texts"] = texts
    return out


@measure("attach_hangs")
def attach_hangs(
    groups: dict[str, list[dict]],
    *,
    hang_mode: str,
    hang_divisor: int,
    repo: Path,
) -> dict[str, list[dict]]:
    """mandatory：对本表已到达的名单按 hang_divisor 挂前 k 条。条数随精排后列表，不回头用 N4 topk。"""
    if hang_mode == "autonomous":
        return groups
    if hang_mode != "mandatory":
        raise WikiError(f"未知 hang_mode={hang_mode}")
    store = WikiStore(repo)
    out: dict[str, list[dict]] = {}
    for name, hits in groups.items():
        k = hang_k(len(hits), hang_divisor) if hits else 0
        selected = hits[:k]
        tid_cid: dict[str, str] = {}
        for hit in selected:
            tid = str(hit.get("text_id") or "")
            cid = str(hit.get("corpus_id") or "")
            if not cid:
                raise WikiError(f"命中缺 corpus_id text_id={tid}")
            if tid in tid_cid and tid_cid[tid] != cid:
                raise WikiError(f"篇号冲突 text_id={tid}")
            tid_cid[tid] = cid
        store.preload_chain(list(tid_cid))
        by_leaf: dict[str, list[str]] = {}
        for hit in selected:
            tid = str(hit.get("text_id") or "")
            leaf = str(store.text(tid, corpus_id=tid_cid[tid]).get("unit_id") or "")
            by_leaf.setdefault(leaf, []).append(tid)
        packs: dict[str, dict] = {}
        for leaf, ids in by_leaf.items():
            packs[leaf] = hang(
                repo,
                ids,
                store=store,
                corpus_ids=[tid_cid[t] for t in ids],
            )[0]
        new_hits = []
        for i, hit in enumerate(hits):
            item = dict(hit)
            if i < k:
                tid = str(hit.get("text_id") or "")
                leaf = str(store.text(tid, corpus_id=tid_cid[tid]).get("unit_id") or "")
                item["hang"] = _copy_scores(packs[leaf], selected)
            new_hits.append(item)
        out[name] = new_hits
    return out


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(description="按 text_id 追祖先链摘要 + 命中正文。")
    p.add_argument("--text-id", action="append", dest="text_ids", required=True)
    p.add_argument("--hang-divisor", type=int, default=None)
    p.add_argument("--repo", type=Path, default=None, help=argparse.SUPPRESS)
    return p


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    repo = args.repo or ROOT
    try:
        packs = hang(repo, args.text_ids)
    except WikiError as exc:
        print(f"hang 失败: {exc}", file=sys.stderr)
        return 1
    for i, pack in enumerate(packs, start=1):
        print(f"[hang] pack={i}")
        for node in pack["chain"]:
            print(
                f"  L{node['unit_level']}  {node['unit_id']}  {node['unit_title']}  "
                f"{node['unit_abstract']}"
            )
        for row in pack["texts"]:
            print(f"  text {row['text_id']}")
            print(row["retrieval_text"])
    return 0


if __name__ == "__main__":
    sys.exit(main())
