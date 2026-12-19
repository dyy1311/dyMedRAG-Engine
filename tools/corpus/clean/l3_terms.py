"""L3 开放中英对照的解析与清洗（Wikidata SPARQL / HPO babelon）。

ingest 保留官方对照与二字词；最短中文长度、最长子串、不 stem「病」是 N2 查询侧规则。
"""
from __future__ import annotations

import csv
import io
import json
import re
import unicodedata
from pathlib import Path
from typing import Iterable

CONTROL = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")
ZERO_WIDTH = re.compile(r"[\u200b-\u200f\ufeff]")
CJK = re.compile(r"[\u4e00-\u9fff]")
HPO_KEEP_STATUS = frozenset({"OFFICIAL", "CONSENSUS"})
ZH_LANGS = frozenset({"zh", "zh-hans", "zh-cn", "zh-sg"})


def clean_label(text: str) -> str:
    """去控制符/零宽，NFC，压缩空白。"""
    s = unicodedata.normalize("NFC", str(text or ""))
    s = CONTROL.sub("", s)
    s = ZERO_WIDTH.sub("", s)
    return " ".join(s.split()).strip()


def has_cjk(text: str) -> bool:
    return bool(CJK.search(text))


def accept_term(zh: str, en: str) -> str | None:
    """返回丢弃原因；None 表示可入库。二字中文保留。"""
    zh = clean_label(zh)
    en = clean_label(en)
    if not zh or not en:
        return "empty"
    if not has_cjk(zh):
        return "no_cjk"
    if not any(c.isalpha() for c in en):
        return "no_alpha"
    low = en.casefold()
    if low.endswith("(disambiguation)") or zh.endswith("消歧义"):
        return "disambiguation"
    return None


def _qid(uri: str) -> str:
    s = str(uri or "").rstrip("/")
    return s.rsplit("/", 1)[-1]


def _lit(binding: dict, key: str) -> tuple[str, str]:
    cell = binding.get(key) or {}
    return str(cell.get("value") or ""), str(cell.get("xml:lang") or "").casefold()


def parse_sparql_json(data: dict, *, prop: str, kind: str) -> list[dict]:
    """SPARQL JSON → 行。无汉字的 zh 丢弃。"""
    bindings = ((data or {}).get("results") or {}).get("bindings") or []
    out: list[dict] = []
    for b in bindings:
        if not isinstance(b, dict):
            continue
        item, _ = _lit(b, "item")
        if not item:
            item = str((b.get("item") or {}).get("value") or "")
        zh, zh_lang = _lit(b, "zh")
        en, _ = _lit(b, "en")
        if zh_lang and zh_lang not in ZH_LANGS:
            continue
        zh, en = clean_label(zh), clean_label(en)
        reason = accept_term(zh, en)
        if reason:
            continue
        out.append({
            "id": _qid(item),
            "title_zh": zh,
            "title_en": en,
            "source": "wikidata",
            "kind": kind,
            "prop": prop,
            "ext_id": _lit(b, "id")[0],
            "status": "",
        })
    return out


def parse_babelon_tsv(text: str, *, filename: str = "") -> list[dict]:
    """HPO babelon/synonyms TSV。只留 OFFICIAL/CONSENSUS，且译文语言为中文。"""
    raw = text.lstrip("\ufeff")
    reader = csv.DictReader(io.StringIO(raw), delimiter="\t")
    kind = "alias" if "synonym" in filename.casefold() else "label"
    out: list[dict] = []
    for row in reader:
        if not row:
            continue
        lang = (row.get("translation_language") or "").strip().casefold()
        if lang and not lang.startswith("zh"):
            continue
        status = (row.get("translation_status") or "").strip().upper()
        if status not in HPO_KEEP_STATUS:
            continue
        zh = clean_label(row.get("translation_value") or "")
        en = clean_label(row.get("source_value") or "")
        hid = clean_label(row.get("subject_id") or "")
        if accept_term(zh, en):
            continue
        out.append({
            "id": hid,
            "title_zh": zh,
            "title_en": en,
            "source": "hpo",
            "kind": kind,
            "prop": clean_label(row.get("predicate_id") or ""),
            "ext_id": hid,
            "status": status,
        })
    return out


def normalize_records(rows: Iterable[dict], source: str) -> list[dict]:
    """同中英对去重；label 优先于 alias。"""
    ranked: dict[tuple[str, str], dict] = {}
    order = {"label": 0, "alias": 1}
    for row in rows:
        zh = clean_label(row.get("title_zh") or "")
        en = clean_label(row.get("title_en") or "")
        if accept_term(zh, en):
            continue
        rec = {
            "id": str(row.get("id") or ""),
            "title_zh": zh,
            "title_en": en,
            "source": source,
            "kind": str(row.get("kind") or "label"),
            "prop": str(row.get("prop") or ""),
            "ext_id": str(row.get("ext_id") or ""),
            "status": str(row.get("status") or ""),
        }
        key = (zh, en)
        old = ranked.get(key)
        if old is None or order.get(rec["kind"], 9) < order.get(old["kind"], 9):
            ranked[key] = rec
    out = list(ranked.values())
    out.sort(key=lambda r: (r["title_zh"], r["title_en"], r["id"]))
    return out


def dump_jsonl(path: Path, rows: list[dict]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    with tmp.open("w", encoding="utf-8") as fh:
        for rec in rows:
            fh.write(json.dumps(rec, ensure_ascii=False) + "\n")
    tmp.replace(path)


def load_wikidata_raw(raw_path: Path) -> list[dict]:
    rows: list[dict] = []
    for line in raw_path.read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        rec = json.loads(line)
        rows.extend(parse_sparql_json(
            rec.get("response") or {},
            prop=str(rec.get("prop") or ""),
            kind=str(rec.get("kind") or "label"),
        ))
    return rows


def load_hpo_raw(raw_dir: Path) -> list[dict]:
    rows: list[dict] = []
    for path in sorted(raw_dir.glob("hp-zh*.tsv")):
        rows.extend(parse_babelon_tsv(path.read_text(encoding="utf-8"), filename=path.name))
    return rows
