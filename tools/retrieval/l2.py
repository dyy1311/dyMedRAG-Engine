"""L2 旁路：中英替换后 entity_keys 精确匹配 → set_id → 六安全段。不进 FTS5/Qdrant。"""
from __future__ import annotations

import json
import sqlite3
from pathlib import Path
from typing import Any

from tools.retrieval.timing import measure
from tools.retrieval.terms import TermTables, align_drug_name

ROOT = Path(__file__).resolve().parents[2]
A4_REL = Path("corpus/ingest/l2_spl/spl_drugs.jsonl")
A5_REL = Path("corpus/ingest/l2_spl/spl_sections.jsonl")
SIDECAR_REL = Path("vector/index/v1/l2_safety.sqlite")

_DDL = """
CREATE TABLE IF NOT EXISTS safety_section (
    set_id TEXT NOT NULL,
    section_type TEXT NOT NULL,
    ordinal INTEGER NOT NULL,
    text TEXT NOT NULL
)
"""
_IDX = "CREATE INDEX IF NOT EXISTS idx_safety ON safety_section(set_id, section_type, ordinal)"


class L2Error(RuntimeError):
    """药名未命中 / 多候选 / sidecar 缺失。"""

    def __init__(self, message: str, *, exit_code: int = 1, payload: dict | None = None):
        super().__init__(message)
        self.exit_code = exit_code
        self.payload = payload or {}


def is_set_id(value: str) -> bool:
    """DailyMed set_id：四段连字符 UUID。与 fetch_safety 入参判定同源。"""
    return str(value or "").strip().count("-") == 4


class DrugCatalog:
    """查询先定位，旧部署按需加载 A4。回退缓存仅在本轮有效。"""

    def __init__(self, repo: Path, *, enabled: bool = True):
        self.enabled = enabled
        self.repo = repo
        self.path = repo / A4_REL
        self._fallback = None

    def _rows(self):
        version = self.path.stat()
        stamp = (version.st_ino, version.st_size, version.st_mtime_ns, version.st_ctime_ns)
        if self._fallback is None or self._fallback[0] != stamp:
            self._fallback = (stamp, load_drugs(self.path))
        return self._fallback[1]

    def candidates(self, kind: str, key: str) -> list[dict]:
        from tools.retrieval.offsets import drug_lookup
        if not self.enabled:
            return []
        rows = drug_lookup(self.repo, self.path, kind, key)
        return self._rows() if rows is None else rows

    def names(self) -> set[str]:
        from tools.retrieval.offsets import drug_lookup
        if not self.enabled:
            return set()
        keys = drug_lookup(self.repo, self.path, "alias")
        if keys is None:
            keys = {str(k).strip().casefold() for r in self._rows() for k in r.get("entity_keys") or []}
        return {k for k in keys if len(k) >= 4}


def lookup_drug(set_id: str, drugs: list[dict] | DrugCatalog) -> dict | None:
    """按 set_id 精确取 A4 一行。0 或 n 行返回 None，禁止默抽。"""
    sid = str(set_id or "").strip()
    if isinstance(drugs, DrugCatalog):
        drugs = drugs.candidates("id", sid)
    hits = [row for row in drugs if str(row.get("set_id") or "") == sid]
    if len(hits) != 1:
        return None
    return hits[0]


def sidecar_missing(path: Path) -> None:
    raise L2Error(f"未建 L2 sidecar: {path}。先运行 build_l2_safety --apply", exit_code=2)


def load_drugs(path: Path) -> list[dict]:
    rows = []
    with path.open(encoding="utf-8") as fh:
        for line in fh:
            line = line.strip()
            if line:
                rows.append(json.loads(line))
    return rows


def _candidate_view(row: dict) -> dict:
    return {
        "set_id": row.get("set_id"),
        "drug_name": row.get("drug_name"),
        "version_date": row.get("version_date"),
        "entity_keys": list(row.get("entity_keys") or []),
    }


@measure("resolve_drug")
def resolve_drug(
    name: str,
    drugs: list[dict] | DrugCatalog,
    *,
    tables: TermTables | None = None,
) -> dict:
    """中英替换后 entity_keys 大小写折叠精确匹配。0 行失败；n 行列候选，禁止默抽。"""
    raw = name.strip()
    aligned = align_drug_name(raw, tables)
    key = aligned.casefold()
    if isinstance(drugs, DrugCatalog):
        drugs = drugs.candidates("alias", key)
    hits = []
    for row in drugs:
        keys = [str(k).strip().casefold() for k in (row.get("entity_keys") or [])]
        if key in keys:
            hits.append(row)
    payload = {"query": raw, "aligned": aligned}
    if not hits:
        raise L2Error("未命中药物", payload=payload)
    if len(hits) > 1:
        payload["candidates"] = [_candidate_view(row) for row in hits]
        parts = [
            f"{row.get('set_id')} {row.get('drug_name')} {row.get('version_date')}"
            for row in hits
        ]
        raise L2Error("多条候选，禁止默抽：\n  " + "\n  ".join(parts), payload=payload)
    return hits[0]


def build_sidecar(conn: sqlite3.Connection, sections: list[dict]) -> int:
    """投影 is_safety=true 的行。返回写入条数。"""
    conn.execute(_DDL)
    conn.execute(_IDX)
    conn.execute("DELETE FROM safety_section")
    n = 0
    with conn:
        for row in sections:
            if not row.get("is_safety"):
                continue
            text = str(row.get("text") or "")
            conn.execute(
                "INSERT INTO safety_section(set_id, section_type, ordinal, text) VALUES (?,?,?,?)",
                (
                    str(row["set_id"]),
                    str(row["section_type"]),
                    int(row["ordinal"]),
                    text,
                ),
            )
            n += 1
    return n


def iter_safety_sections(path: Path):
    """只产出 A5 中 is_safety=true 的行，不把全文件载入内存。"""
    with path.open(encoding="utf-8") as fh:
        for line in fh:
            line = line.strip()
            if not line:
                continue
            row = json.loads(line)
            if row.get("is_safety"):
                yield row


def fetch_safety(set_id: str, db_path: Path, section_types: list[str]) -> dict[str, dict[str, Any]]:
    if not db_path.is_file():
        sidecar_missing(db_path)
    conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
    try:
        out: dict[str, dict[str, Any]] = {}
        for st in section_types:
            rows = conn.execute(
                "SELECT text FROM safety_section WHERE set_id=? AND section_type=? "
                "ORDER BY ordinal",
                (set_id, st),
            ).fetchall()
            parts = [r[0] for r in rows if str(r[0] or "").strip()]
            if parts:
                out[st] = {"status": "ok", "text": "\n".join(parts)}
            else:
                out[st] = {"status": "missing", "text": "未检索到"}
        return out
    finally:
        conn.close()
