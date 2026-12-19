#!/usr/bin/env python3
"""fetch_wikidata.py — 按医学标识符从 Wikidata SPARQL 拉中英标签。

只写 raw jsonl，不写 ingest。标签来自 Wikidata（CC0），不调 UTS。
不拉 P2892（UMLS CUI）：WDQS 整表 JSON 截断且分页 504，MeSH/DOID 等标识已覆盖疾病主轴。
"""
from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path

import requests

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT))

from tools.corpus import config as _cfg  # noqa: E402
from tools.corpus.log import get_logger, setup_logging  # noqa: E402

log = get_logger(__name__)

RAW_DIR = _cfg.path("l3_wikidata_raw")
ENDPOINT = "https://query.wikidata.org/sparql"
UA = "MediRAG/1.0 (medical education research; Linux)"
SLEEP_S = 1.0
TIMEOUT = 90

# 医学标识符锚定，覆盖疾病/药/表型/解剖/基因，不按评测题裁剪。
WD_PROPS = (
    ("P486", "MeSH"),
    ("P699", "DOID"),
    ("P1748", "NCIT"),
    ("P1550", "Orphanet"),
    ("P7807", "ICD-11"),
    ("P4226", "ICD-10-CM"),
    ("P595", "ATC"),
    ("P3345", "RxNorm"),
    ("P3841", "HPO"),
    ("P492", "OMIM"),
    ("P1402", "FMA"),
    ("P353", "HGNC"),
)


PAGE = 5000


def sparql_query(query: str, session: requests.Session | None = None) -> dict:
    sess = session or requests.Session()
    headers = {
        "User-Agent": UA,
        "Accept": "application/sparql-results+json",
    }
    last: Exception | None = None
    for attempt in range(1, 4):
        try:
            r = sess.post(
                ENDPOINT,
                data={"query": query},
                headers=headers,
                timeout=TIMEOUT,
            )
            if r.status_code == 504:
                raise requests.HTTPError("504", response=r)
            r.raise_for_status()
            # WDQS 标签里偶发未转义控制符，strict=False 才能读完官方 JSON
            data = json.loads(r.content.decode("utf-8"), strict=False)
            if not isinstance(data, dict):
                raise ValueError("SPARQL 响应不是对象")
            return data
        except (requests.RequestException, ValueError, json.JSONDecodeError) as exc:
            last = exc
            log.warning(f"SPARQL 失败 attempt={attempt}: {exc}")
            time.sleep(2 * attempt)
    raise RuntimeError(f"SPARQL 失败: {last}")


def _query(prop: str, kind: str, *, limit: int | None = None, offset: int = 0) -> str:
    zh_pred = "skos:altLabel" if kind == "alias" else "rdfs:label"
    extra = ""
    if limit is not None:
        extra = f"\nORDER BY ?item ?zh\nLIMIT {int(limit)} OFFSET {int(offset)}"
    return f"""
SELECT ?item ?id ?en ?zh WHERE {{
  ?item wdt:{prop} ?id .
  ?item rdfs:label ?en . FILTER(LANG(?en) = "en")
  ?item {zh_pred} ?zh . FILTER(LANG(?zh) = "zh")
}}{extra}
""".strip()


def fetch_prop(prop: str, kind: str, session: requests.Session) -> dict:
    """先整表拉；截断 JSON / 504 再按页 ORDER BY 拉全。"""
    try:
        return sparql_query(_query(prop, kind), session=session)
    except RuntimeError as exc:
        log.warning(f"{prop} {kind} 整表失败，改分页: {exc}")
    bindings: list[dict] = []
    offset = 0
    while True:
        data = sparql_query(
            _query(prop, kind, limit=PAGE, offset=offset), session=session
        )
        chunk = ((data.get("results") or {}).get("bindings") or [])
        bindings.extend(chunk)
        log.info(f"  page offset={offset} +{len(chunk)}")
        if len(chunk) < PAGE:
            break
        offset += PAGE
        time.sleep(SLEEP_S)
    return {"results": {"bindings": bindings}}


def jobs() -> list[tuple[str, str, str]]:
    out: list[tuple[str, str, str]] = []
    for prop, _name in WD_PROPS:
        out.append((prop, "label", _query(prop, "label")))
        out.append((prop, "alias", _query(prop, "alias")))
    return out


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="抓取 Wikidata 医学中英标签到 raw")
    g = ap.add_mutually_exclusive_group()
    g.add_argument("--dry-run", action="store_true", default=None)
    g.add_argument("--apply", action="store_true")
    g.add_argument("--verify", action="store_true")
    args = ap.parse_args(argv)
    dest = RAW_DIR / "wikidata_sparql.jsonl"
    planned = jobs()

    if args.verify:
        if not dest.is_file():
            log.error(f"缺少 {dest}")
            return 1
        n = sum(1 for l in dest.open(encoding="utf-8") if l.strip())
        if n != len(planned):
            log.error(f"行数 {n} != 计划 {len(planned)}")
            return 1
        log.info(f"[verify] {dest} {n} 行")
        return 0

    log.info(f"计划 {len(planned)} 次 SPARQL → {dest}")
    if not args.apply:
        for prop, kind, _q in planned:
            log.info(f"  {prop} {kind}")
        log.info("dry-run，未请求")
        return 0

    RAW_DIR.mkdir(parents=True, exist_ok=True)
    tmp = dest.with_name(dest.name + ".tmp")
    done = 0
    if tmp.is_file():
        done = sum(1 for line in tmp.open(encoding="utf-8") if line.strip())
        log.info(f"续写 {tmp} 已有 {done} 行")
    sess = requests.Session()
    mode = "a" if done else "w"
    with tmp.open(mode, encoding="utf-8") as fh:
        for i, (prop, kind, query) in enumerate(planned, 1):
            if i <= done:
                continue
            log.info(f"[{i}/{len(planned)}] {prop} {kind}")
            data = fetch_prop(prop, kind, sess)
            n = len(((data.get("results") or {}).get("bindings") or []))
            log.info(f"  bindings={n}")
            fh.write(json.dumps(
                {"prop": prop, "kind": kind, "response": data},
                ensure_ascii=False,
            ) + "\n")
            fh.flush()
            time.sleep(SLEEP_S)
    tmp.replace(dest)
    log.info(f"已写 {dest} ({dest.stat().st_size} bytes)")
    return 0


if __name__ == "__main__":
    setup_logging()
    sys.exit(main())
