#!/usr/bin/env python3
"""fetch_icd11.py — 抓取 ICD-11 术语（中英对照，L3 术语层）

前置：需先在 https://icd.who.int/icdapi 申请 Client ID / Client Secret，
写入项目 .env（ICD11_CLIENT_ID / ICD11_CLIENT_SECRET）。

用法：
  python tools/corpus/fetch/fetch_icd11.py [--release 2025-01] [--max N] [--workers 50]

输出：
  corpus/terminology/icd11/icd11_terms.jsonl   # 每行：code / title_en / title_zh

说明：WHO API 单请求约 2.7s，故用分层并发 BFS + 并发抓中文；token 失效时自动刷新。
"""
import argparse
import json
import os
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

import requests

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT))

from tools.corpus import config as _cfg  # noqa: E402
from tools.corpus.log import get_logger, setup_logging  # noqa: E402
log = get_logger(__name__)


OUT_DIR = _cfg.path("l3_icd11")

TOKEN_URL = "https://icdaccessmanagement.who.int/connect/token"
SCOPE = "icdapi_access"
API = "https://id.who.int/icd"

_token = {"value": None, "ts": 0.0}
_token_lock = threading.Lock()
T = 3600  # token 刷新周期（秒）


def load_env() -> tuple[str, str]:
    vals = {}
    env_file = ROOT / ".env"
    if env_file.exists():
        for line in env_file.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if line and not line.startswith("#") and "=" in line:
                k, v = line.split("=", 1)
                vals[k.strip()] = v.strip()
    cid = os.environ.get("ICD11_CLIENT_ID") or vals.get("ICD11_CLIENT_ID")
    cs = os.environ.get("ICD11_CLIENT_SECRET") or vals.get("ICD11_CLIENT_SECRET")
    return cid, cs


def refresh_token(client_id: str, client_secret: str) -> str:
    with _token_lock:
        if _token["value"] and time.time() - _token["ts"] < T:
            return _token["value"]
        r = requests.post(TOKEN_URL, data={
            "grant_type": "client_credentials",
            "client_id": client_id,
            "client_secret": client_secret,
            "scope": SCOPE,
        }, timeout=30)
        r.raise_for_status()
        _token["value"] = r.json()["access_token"]
        _token["ts"] = time.time()
        return _token["value"]


def get(url: str, lang: str, cid: str, cs: str) -> dict | None:
    for attempt in range(2):
        token = refresh_token(cid, cs)
        h = {"Authorization": f"Bearer {token}", "API-Version": "v2",
             "Accept-Language": lang, "Accept": "application/json"}
        try:
            r = requests.get(url, headers=h, timeout=40)
            if r.status_code == 401 and attempt == 0:
                _token["ts"] = 0.0  # 强制刷新
                continue
            r.raise_for_status()
            return r.json()
        except Exception:
            return None
    return None


def title_of(d: dict) -> str:
    t = d.get("title")
    return t.get("@value", "") if isinstance(t, dict) else ""


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--release", default="2025-01")
    ap.add_argument("--max", type=int, default=0, help="0=全部")
    ap.add_argument("--workers", type=int, default=50)
    args = ap.parse_args()

    cid, cs = load_env()
    if not cid or not cs:
        log.error("缺少 ICD11_CLIENT_ID / ICD11_CLIENT_SECRET（.env 或环境变量）")
        sys.exit(2)

    OUT_DIR.mkdir(parents=True, exist_ok=True)
    out = OUT_DIR / "icd11_terms.jsonl"

    log.info(f"[1/3] 分层并发 BFS（release={args.release}, {args.workers} workers）...")
    root_url = f"{API}/release/11/{args.release}/mms"
    root = get(root_url, "en", cid, cs)
    if not root:
        log.error("无法获取 MMS 线性化根节点")
        sys.exit(1)

    entries = []   # 保持顺序的实体列表
    seen = set()
    level = [c for c in root.get("child", []) if isinstance(c, str)]
    while level and (args.max == 0 or len(entries) < args.max):
        # 本层去重
        fresh = [u for u in level if u not in seen]
        seen.update(fresh)
        if not fresh:
            break
        ds = []
        with ThreadPoolExecutor(max_workers=args.workers) as ex:
            fs = {ex.submit(get, u, "en", cid, cs): u for u in fresh}
            for f in as_completed(fs):
                ds.append((fs[f], f.result()))
        next_level = []
        for u, d in ds:
            if d is None:
                continue
            entries.append({"code": d.get("code", ""), "title_en": title_of(d), "url": u})
            for c in d.get("child", []):
                if isinstance(c, str) and c not in seen:
                    next_level.append(c)
        log.info(f"  ... 累计 {len(entries)} 实体（本层 {len(fresh)}）")
        level = next_level
    log.info(f"[1/3] 收集 {len(entries)} 个实体")

    log.info(f"[2/3] 并发抓取中文标题（{args.workers} workers）...")

    def fill_zh(e):
        d = get(e["url"], "zh", cid, cs)
        e["title_zh"] = title_of(d) if d else ""
        return e

    done = 0
    with ThreadPoolExecutor(max_workers=args.workers) as ex:
        fs = [ex.submit(fill_zh, e) for e in entries]
        for _ in as_completed(fs):
            done += 1
            if done % 2000 == 0:
                log.info(f"  ... {done}/{len(entries)}")

    log.info(f"[3/3] 写出 JSONL → {out}")
    with out.open("w", encoding="utf-8") as f:
        for e in entries:
            f.write(json.dumps({
                "code": e["code"],
                "title_en": e["title_en"],
                "title_zh": e.get("title_zh", ""),
            }, ensure_ascii=False) + "\n")

    zh_cnt = sum(1 for e in entries if e.get("title_zh"))
    log.info(f"[done] ICD-11 术语 {len(entries)} 条（含中文 {zh_cnt} 条，"
          f"{zh_cnt / len(entries) * 100:.1f}%）→ {out}")


if __name__ == "__main__":
    setup_logging()
    sys.exit(main())
