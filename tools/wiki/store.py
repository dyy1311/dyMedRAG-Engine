"""读 vector/manifest + unit/text jsonl。非法 id 失败。按篇懒加载。"""
from __future__ import annotations

import json
from pathlib import Path

from tools.retrieval.offsets import selected
from tools.vector.scope import read_jsonl


class WikiError(RuntimeError):
    """缺篇或非法 id。CLI 映射退出码 1。"""


class WikiStore:
    """一篇账本内的 unit/text 索引。"""

    def __init__(self, repo: Path):
        self.repo = Path(repo)
        man = self.repo / "vector" / "manifest.jsonl"
        self.docs = [r for r in read_jsonl(man) if r.get("corpus_id")]
        self._by_cid = {str(r["corpus_id"]): r for r in self.docs}
        self._loaded: set[str] = set()
        self._units: dict[str, dict] = {}
        self._texts: dict[str, dict] = {}

    def preload_chain(self, ids: list[str], *, locate: bool = False) -> None:
        """只填命中的正文与祖先，不能把整篇标记为已加载。"""
        missing = [tid for tid in ids if tid not in self._texts]
        if missing:
            rows = selected(self.repo, self._by_cid, missing, ancestors=True)
            if rows is not None:
                self._texts.update(rows[0])
                self._units.update(rows[1])
            elif locate:
                self._find_texts(set(missing))

    def _find_texts(self, pending: set[str]) -> None:
        # 无索引的 CLI / 追加挂链也只保留命中行。已知篇号时仍按篇读取。
        for doc in self.docs:
            if not doc.get("text_path"):
                continue
            path = self.repo / "vector" / doc["text_path"]
            if not path.is_file():
                continue
            with path.open("rb") as stream:
                for line in stream:
                    if not line.strip():
                        continue
                    row = json.loads(line)
                    tid = row.get("text_id")
                    if tid in pending:
                        if row.get("corpus_id") != doc["corpus_id"]:
                            raise WikiError(f"篇号不符 text_id={tid}")
                        self._texts[tid] = row
                        pending.remove(tid)
                        if not pending:
                            return
        raise WikiError(f"缺 text_id={min(pending)}")

    def _load(self, rec: dict) -> None:
        cid = str(rec["corpus_id"])
        if cid in self._loaded:
            return
        unit_rel = rec.get("unit_path")
        text_rel = rec.get("text_path")
        if unit_rel:
            for row in read_jsonl(self.repo / "vector" / str(unit_rel)):
                uid = str(row.get("unit_id") or "")
                if uid:
                    self._units[uid] = row
        if text_rel:
            for row in read_jsonl(self.repo / "vector" / str(text_rel)):
                tid = str(row.get("text_id") or "")
                if tid:
                    self._texts[tid] = row
        self._loaded.add(cid)

    def ensure_corpus(self, corpus_id: str) -> None:
        rec = self._by_cid.get(corpus_id)
        if rec is None:
            raise WikiError(f"vector/manifest 无 {corpus_id}")
        self._load(rec)

    def _load_corpus(self, corpus_id: str) -> None:
        self.ensure_corpus(corpus_id)

    def _load_all(self) -> None:
        for rec in self.docs:
            self._load(rec)

    def unit(self, unit_id: str, *, corpus_id: str | None = None) -> dict:
        if corpus_id is not None:
            if unit_id not in self._units:
                self.ensure_corpus(corpus_id)
            row = self._units.get(unit_id)
            if not row or row.get("corpus_id") != corpus_id:
                raise WikiError(f"缺 unit_id={unit_id} corpus_id={corpus_id}")
            return row
        if unit_id in self._units:
            return self._units[unit_id]
        # unit_id 以 corpus_id 为前缀（根=corpus_id，子节点 corpus_id:…）
        prefix = unit_id.split(":", 1)[0]
        if prefix in self._by_cid:
            self._load_corpus(prefix)
        if unit_id in self._units:
            return self._units[unit_id]
        self._load_all()
        row = self._units.get(unit_id)
        if row is None:
            raise WikiError(f"非法 unit_id={unit_id}")
        return row

    def text(self, text_id: str, *, corpus_id: str | None = None) -> dict:
        """按 text_id 取切片。

        有 corpus_id：只 ensure 该篇，找不到即失败（不扫全库，避免掩盖篇对不上）。
        无 corpus_id 时优先查定位表，缺表才逐行寻找。
        """
        if text_id in self._texts:
            row = self._texts[text_id]
            if corpus_id and str(row.get("corpus_id") or "") != corpus_id:
                raise WikiError(
                    f"缺 text_id={text_id} corpus_id={corpus_id}"
                )
            return row
        if corpus_id:
            self.ensure_corpus(corpus_id)
            row = self._texts.get(text_id)
            if row is None or row.get("corpus_id") != corpus_id:
                raise WikiError(f"缺 text_id={text_id} corpus_id={corpus_id}")
            return row
        self.preload_chain([text_id], locate=True)
        row = self._texts.get(text_id)
        if row is None:
            raise WikiError(f"缺 text_id={text_id}")
        return row

    def units_for(self, *, level: int | None = None, corpus_id: str | None = None) -> list[dict]:
        if corpus_id is not None:
            self._load_corpus(corpus_id)
        else:
            self._load_all()
        rows = list(self._units.values())
        if corpus_id is not None:
            rows = [r for r in rows if str(r.get("corpus_id") or "") == corpus_id]
        if level is not None:
            rows = [r for r in rows if r.get("unit_level") == level]
        rows.sort(key=lambda r: (str(r.get("corpus_id") or ""), str(r.get("unit_id") or "")))
        return rows

    def own_member_ids(self, unit: dict) -> list[str]:
        """本节点自己挂的块，不含子孙。"""
        own = list(unit.get("member_text_ids") or [])
        child_ids: set[str] = set()
        cid = str(unit.get("corpus_id") or "")
        if cid:
            self._load_corpus(cid)
        for child_id in unit.get("child_unit_ids") or []:
            child = self._units.get(child_id)
            if child is None:
                continue
            child_ids.update(str(x) for x in (child.get("member_text_ids") or []))
        return [tid for tid in own if tid not in child_ids]


def resolve_corpus_ids(
    repo: Path,
    *,
    all_docs: bool = False,
    group: str | None = None,
    corpus: str | None = None,
) -> list[str]:
    """范围互斥：--all / --group / --corpus。权威是 vector/manifest。"""
    flags = int(bool(all_docs)) + int(bool(group)) + int(bool(corpus))
    if flags != 1:
        raise WikiError("范围必须三选一：--all / --group / --corpus")
    docs = [r for r in read_jsonl(Path(repo) / "vector" / "manifest.jsonl") if r.get("corpus_id")]
    if corpus:
        ids = [str(r["corpus_id"]) for r in docs if str(r["corpus_id"]) == corpus]
        if not ids:
            raise WikiError(f"vector/manifest 无 {corpus}")
        return ids
    if group:
        return [str(r["corpus_id"]) for r in docs if str(r.get("group") or "") == group]
    return [str(r["corpus_id"]) for r in docs]
