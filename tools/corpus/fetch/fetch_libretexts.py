#!/usr/bin/env python3
"""fetch_libretexts.py — LibreTexts 页面树/正文抓取

优先发现同一本书下 `NN%3A_Title` 形式的章节页；也可用 `--urls-file` 显式传入
章节 URL 列表（API 需 token 时的人工/API 兜底）。正文抽取复用现有页面结构
`section.mt-content-container`，不是新的清洗器。
"""
from __future__ import annotations

import argparse
import json
import re
import sys
import time
from pathlib import Path
from urllib.parse import urljoin, urlsplit

from lxml import html as lxml_html

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT))

from tools.corpus.fetch import fetch_http  # noqa: E402

get_text = fetch_http.get_text


def page_code(url: str) -> str:
    m = re.findall(r"/(\d+(?:\.\d+)*)%3A_", url)
    return m[-1] if m else "x"


def page_slug(url: str) -> str:
    m = re.findall(r"%3A_([^/\"'?#]+)", url)
    if not m:
        return "page"
    return re.sub(r"[^A-Za-z0-9._-]+", "_", m[-1]).strip("_") or "page"


def discover_links(page_html: str, book_url: str) -> list[str]:
    """同书路径 + 数字章节模式；文档顺序去重。"""
    doc = lxml_html.fromstring(page_html)
    book_path = urlsplit(book_url).path.rstrip("/")
    out: list[str] = []
    seen: set[str] = set()
    for a in doc.xpath("//a[@href]"):
        href = urljoin(book_url + "/", a.get("href") or "")
        p = urlsplit(href)
        if urlsplit(book_url).netloc.lower() != p.netloc.lower():
            continue
        if not p.path.startswith(book_path + "/"):
            continue
        if not re.search(r"/\d+(?:\.\d+)*%3A_", p.path):
            continue
        clean = f"{p.scheme}://{p.netloc}{p.path}"
        if clean in seen:
            continue
        seen.add(clean)
        out.append(clean)
    return out


def extract_page(page_html: str) -> tuple[str, str]:
    doc = lxml_html.fromstring(page_html)
    for bad in doc.xpath("//script | //style | //noscript | //nav | //footer | //header"):
        bad.getparent().remove(bad)
    title_nodes = doc.xpath("//h1")
    title = re.sub(r"\s+", " ", " ".join(title_nodes[0].xpath(".//text()"))).strip() if title_nodes else ""
    secs = doc.xpath('//section[contains(@class,"mt-content-container")]') or doc.xpath("//article")
    if not secs:
        return title, ""
    blocks: list[str] = []
    for el in secs[0].xpath(".//h1 | .//h2 | .//h3 | .//h4 | .//h5 | .//h6 | .//p | .//li"):
        text = re.sub(r"\s+", " ", " ".join(el.xpath(".//text()"))).strip()
        if not text:
            continue
        tag = str(el.tag).lower()
        if tag.startswith("h") and len(tag) == 2 and tag[1].isdigit():
            blocks.append("#" * int(tag[1]) + " " + text)
        else:
            blocks.append(text)
    return title, "\n\n".join(blocks).strip()


def fetch_pages(
    root_url: str,
    outdir: Path | str,
    *,
    license_: str = "unknown",
    urls: list[str] | None = None,
    delay: float = 1.0,
    min_len: int = 200,
    force: bool = False,
    session=None,
) -> dict:
    out = Path(outdir)
    out.mkdir(parents=True, exist_ok=True)
    links = urls
    if links is None:
        root_html = get_text(root_url, session=session)
        links = discover_links(root_html, root_url)
    written = skipped = failed = 0
    errors: list[dict] = []
    for url in links:
        target = out / f"{page_code(url)}_{page_slug(url)}.txt"
        if target.exists() and not force:
            skipped += 1
            continue
        try:
            html = get_text(url, session=session)
            title, body = extract_page(html)
            if len(body) < min_len:
                skipped += 1
                continue
            target.write_text(
                f"# {title or page_slug(url)}\n"
                f"# Source: {url}\n"
                f"# Book: {urlsplit(root_url).path.rsplit('/', 1)[-1]} | License: {license_}\n\n"
                + body + "\n",
                encoding="utf-8",
            )
            written += 1
        except Exception as e:
            failed += 1
            errors.append({"url": url, "error": str(e)})
        time.sleep(max(0.0, delay))
    return {"written": written, "skipped": skipped, "failed": failed,
            "visited": len(links), "errors": errors[:10]}


def main() -> None:
    ap = argparse.ArgumentParser(description="LibreTexts 页面抓取")
    ap.add_argument("root_url")
    ap.add_argument("outdir", type=Path)
    ap.add_argument("--license", dest="license_", default="unknown")
    ap.add_argument("--urls-file", type=Path)
    ap.add_argument("--delay", type=float, default=1.0)
    ap.add_argument("--min-len", type=int, default=200)
    ap.add_argument("--force", action="store_true")
    a = ap.parse_args()
    urls = None
    if a.urls_file:
        urls = [l.strip() for l in a.urls_file.read_text(encoding="utf-8").splitlines() if l.strip()]
    got = fetch_pages(a.root_url, a.outdir, license_=a.license_, urls=urls,
                      delay=a.delay, min_len=a.min_len, force=a.force)
    print(json.dumps({"ok": got["failed"] == 0, **got}, ensure_ascii=False))


if __name__ == "__main__":
    main()
