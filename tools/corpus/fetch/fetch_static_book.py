#!/usr/bin/env python3
"""fetch_static_book.py — 静态书/章节站抓取器

站点差异（允许域、章节链接正则、正文/标题选择器、限速、页数上限）全部来自
`corpus_config.yaml` 的 `fetch.profiles`，代码不写死书名或站点路径。

输出 `{slug}.txt`：
  # {title}
  # Source: {url}
  # Book: {book_title} | License: {license}

之后交给 `clean_corpus.clean_text` 与 QA；本工具只负责抓取/正文抽取，不承担清洗规则。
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


def _clean(s: str) -> str:
    return re.sub(r"\s+", " ", s).strip()


def extract_links(
    page_html: str,
    base_url: str,
    *,
    allowed_domains: set[str] | None = None,
    chapter_pattern: str = "",
    max_pages: int = 0,
) -> list[str]:
    """提取同域、匹配章节正则的链接（文档顺序去重）。"""
    pattern = re.compile(chapter_pattern) if chapter_pattern else None
    allowed = {d.lower() for d in (allowed_domains or {urlsplit(base_url).netloc})}
    out: list[str] = []
    seen: set[str] = set()
    # 用原始 HTML 抽 href：部分静态站标记不完整，lxml 树会截断尾部链接
    for href in re.findall(r"""href=["']([^"']+)["']""", page_html, flags=re.I):
        href = href.strip()
        if not href or href.startswith(("#", "mailto:", "javascript:")):
            continue
        url = urljoin(base_url, href)
        p = urlsplit(url)
        if p.scheme not in ("http", "https") or p.netloc.lower() not in allowed:
            continue
        clean_url = f"{p.scheme}://{p.netloc}{p.path.rstrip('/')}"
        if pattern and not pattern.search(p.path):
            continue
        if clean_url in seen:
            continue
        seen.add(clean_url)
        out.append(clean_url)
        if max_pages and len(out) >= max_pages:
            break
    return out


def extract_content(page_html: str, *, content_selector: str, title_selector: str = "h1") -> tuple[str, str]:
    """抽取标题与正文；正文按 h1-h6/p/li 还原为可读文本。"""
    doc = lxml_html.fromstring(page_html)
    for bad in doc.xpath("//script | //style | //noscript | //nav | //header | //footer | //aside"):
        bad.getparent().remove(bad)
    title_nodes = doc.xpath(f"//{title_selector}") if title_selector else []
    title = _clean(" ".join(title_nodes[0].xpath(".//text()"))) if title_nodes else ""
    body_nodes = doc.xpath(f"//{content_selector}") if content_selector else []
    if not body_nodes:
        body_nodes = doc.xpath("//article") or doc.xpath("//main")
    if not body_nodes:
        return title, ""
    root = body_nodes[0]
    blocks: list[str] = []
    for el in root.xpath(".//h1 | .//h2 | .//h3 | .//h4 | .//h5 | .//h6 | .//p | .//li"):
        text = _clean(" ".join(el.xpath(".//text()")))
        if not text:
            continue
        tag = str(el.tag).lower()
        if tag.startswith("h") and len(tag) == 2 and tag[1].isdigit():
            blocks.append("#" * int(tag[1]) + " " + text)
        else:
            blocks.append(text)
    return title, "\n\n".join(blocks).strip()


def _slug(url: str) -> str:
    path = urlsplit(url).path.rstrip("/")
    raw = path.rsplit("/", 1)[-1] or urlsplit(url).netloc
    s = re.sub(r"[^A-Za-z0-9._-]+", "_", raw).strip("_")
    return s or "index"


def crawl(
    root_url: str,
    outdir: Path | str,
    profile: dict,
    *,
    delay: float = 1.0,
    max_pages: int = 0,
    force: bool = False,
    dry_run: bool = False,
    session=None,
) -> dict:
    """从目录页 BFS 抓取章节，写 `{slug}.txt`；已存在默认跳过。"""
    out = Path(outdir)
    out.mkdir(parents=True, exist_ok=True)
    limit = max_pages or int(profile.get("max_pages", 0) or 0)
    min_chars = int(profile.get("min_chars", 200) or 200)
    root = root_url
    root_html = get_text(root, session=session)
    links = extract_links(
        root_html, root,
        allowed_domains=set(profile.get("allowed_domains", [])),
        chapter_pattern=profile.get("chapter_pattern", ""),
        max_pages=limit,
    )
    if profile.get("include_root"):
        links = [root] + links

    written = skipped = failed = 0
    errors: list[dict] = []
    for url in links[:limit] if limit else links:
        name = _slug(url) + ".txt"
        target = out / name
        if target.exists() and not force:
            skipped += 1
            continue
        try:
            page = get_text(url, session=session)
            title, body = extract_content(
                page,
                content_selector=profile.get("content_selector", "article"),
                title_selector=profile.get("title_selector", "h1"),
            )
            if len(body) < min_chars:
                skipped += 1
                continue
            if dry_run:
                written += 1
                continue
            header = (
                f"# {title or _slug(url)}\n"
                f"# Source: {url}\n"
                f"# Book: {profile.get('book_title', '')} | License: {profile.get('license', 'unknown')}\n\n"
            )
            target.write_text(header + body + "\n", encoding="utf-8")
            written += 1
        except Exception as e:  # 保留失败证据，继续下一章
            failed += 1
            errors.append({"url": url, "error": str(e)})
        time.sleep(max(0.0, delay))
    return {"root": root, "written": written, "skipped": skipped,
            "failed": failed, "visited": len(links), "errors": errors[:10]}


def main() -> None:
    ap = argparse.ArgumentParser(description="静态书/章节站抓取")
    ap.add_argument("root_url")
    ap.add_argument("outdir", type=Path)
    ap.add_argument("--profile", required=True, help="corpus_config.yaml fetch.profiles 名称")
    ap.add_argument("--delay", type=float, default=None)
    ap.add_argument("--max-pages", type=int, default=0)
    ap.add_argument("--force", action="store_true")
    ap.add_argument("--dry-run", action="store_true")
    a = ap.parse_args()

    from tools.corpus import config as _cfg
    profiles = (_cfg.load().get("fetch", {}) or {}).get("profiles", {}) or {}
    if a.profile not in profiles:
        raise SystemExit(f"未知 profile: {a.profile}（可选 {sorted(profiles)}）")
    profile = profiles[a.profile]
    delay = a.delay if a.delay is not None else float(profile.get("delay", 1.0))
    got = crawl(a.root_url, a.outdir, profile, delay=delay,
                max_pages=a.max_pages, force=a.force, dry_run=a.dry_run)
    print(json.dumps({"ok": got["failed"] == 0, **got}, ensure_ascii=False))


if __name__ == "__main__":
    main()
