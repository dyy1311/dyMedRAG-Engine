#!/usr/bin/env python3
"""fetch_libretexts_book.py — LibreTexts 教科书递归抓取器

背景：LibreTexts 整本/单章 PDF 端点只返回目录，正文须抓 HTML。不同书结构不同：
- 章节页直接含正文（如 Wong《Cells》）
- 章节页是目录页，正文在子节页（如 Ahern《Biochemistry Free For All》）

策略：递归遍历书的页面树，凡页面含正文（section.mt-content-container 文本 ≥ 阈值）
即保存；同时提取该页子页链接继续递归，兼容两种结构。

用法：
  python tools/corpus/fetch/fetch_libretexts_book.py <书首页URL> <输出目录> [license] [--delay 秒] [--min-len N]

输出：<输出目录>/NN[.MM]_标题.txt，每篇头部带 license 与出处；断点续跑（已存在跳过）。
"""
import re
import sys
import time
from pathlib import Path
from urllib.parse import unquote

import requests
from lxml import html

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT))

from tools.corpus.log import get_logger, setup_logging  # noqa: E402
log = get_logger(__name__)


UA = {"User-Agent": "Mozilla/5.0"}
MIN_LEN = 500


def clean(text: str) -> str:
    # 去 CDATA 包装的 JS 残留（AutoAttribution / hypothesisConfig 等，兼容 <![ 与 [[ 变体）
    text = re.sub(r"/\*[<!]*\[CDATA\[[<!]*\*/.*?/\*\]\]>\*/", "", text, flags=re.S)
    text = re.sub(r"window\.hypothesisConfig[\s\S]*?\n", "\n", text)
    text = re.sub(r"[ \t]+", " ", text)
    text = re.sub(r"\n{3,}", "\n\n", text)
    return text.strip()


def extract_body(cd) -> str:
    """提取正文：<section class="mt-content-container">（排除 MathJax/导航/页脚）。"""
    for bad in cd.xpath("//script | //style | //noscript"):
        bad.getparent().remove(bad)
    sec = cd.xpath('//section[contains(@class,"mt-content-container")]')
    if not sec:
        sec = cd.xpath("//article")  # fallback
    if not sec:
        return ""
    root = sec[0]
    blocks = []
    for el in root.xpath(".//p | .//h1 | .//h2 | .//h3 | .//h4 | .//h5 | .//h6 | .//li"):
        t = clean(" ".join(el.xpath(".//text()")))
        if t:
            blocks.append(t)
    return "\n\n".join(blocks)


def page_code(href: str) -> str:
    """从 URL 提取编号：02、2.1、2.1.1 等（取最后一个编号，即当前页）。"""
    m = re.findall(r"/(\d+(?:\.\d+)*)%3A_", href)
    return m[-1] if m else "x"


def page_slug(href: str) -> str:
    """从 URL 提取标题 slug（取最后一个 %3A_ 后的标题，即当前页标题）。"""
    m = re.findall(r"%3A_([^/\"'?#]+)", href)
    if not m:
        return "page"
    slug = unquote(m[-1]).replace("%2b", " ").replace("_", " ")
    slug = re.sub(r"[^A-Za-z0-9 -]", "", slug)
    return slug[:80].strip()


def fetch(url: str, retries: int = 3):
    """带重试的 GET（LibreTexts 偶发 ConnectionReset）。"""
    last = None
    for i in range(retries):
        try:
            r = requests.get(url, headers=UA, timeout=30)
            r.raise_for_status()
            return r
        except Exception as e:
            last = e
            if i < retries - 1:
                time.sleep(2 * (i + 1))
    raise last


def extract_child_links(cd, book_path: str) -> list[str]:
    """提取当前页面的子页链接（该书路径下的更深层编号页面）。"""
    links = set()
    for a in cd.xpath("//a[@href]"):
        href = a.get("href", "")
        if book_path not in href:
            continue
        if not re.search(r"/\d+(\.\d+)*%3A_", href):
            continue
        if any(x in href for x in ("Special:", "@api", "UserLogin", "Special%3A")):
            continue
        links.add(href)
    return sorted(links)


def main() -> None:
    if len(sys.argv) < 3:
        print(__doc__)
        sys.exit(2)
    root_url = sys.argv[1]
    outdir = Path(sys.argv[2])
    license_ = sys.argv[3] if len(sys.argv) > 3 else "CC BY-NC-SA 4.0"
    delay = 1.5
    if "--delay" in sys.argv:
        delay = float(sys.argv[sys.argv.index("--delay") + 1])
    if "--min-len" in sys.argv:
        global MIN_LEN
        MIN_LEN = int(sys.argv[sys.argv.index("--min-len") + 1])
    outdir.mkdir(parents=True, exist_ok=True)

    # 书路径前缀：用于过滤该书下的子页链接
    book_path = "/".join(root_url.rstrip("/").split("/")[3:])

    r = fetch(root_url)
    doc = html.fromstring(r.content)
    title = "".join(doc.xpath("//h1[1]//text()")).strip() or Path(root_url).name

    visited: set[str] = set()
    queue = extract_child_links(doc, book_path)
    ok = fail = skip = 0

    log.info(f"[index] 《{title}》开始递归抓取 → {outdir}")
    while queue:
        href = queue.pop(0)
        if href in visited:
            continue
        visited.add(href)
        code = page_code(href)
        slug = page_slug(href)
        out = outdir / f"{code}_{slug}.txt"
        try:
            c = fetch(href)
            cd = html.fromstring(c.content)
            body = extract_body(cd)
            # 继续递归子页（无论本页是否保存）
            queue.extend(extract_child_links(cd, book_path))
            if len(body) >= MIN_LEN:
                if out.exists():
                    skip += 1
                else:
                    header = (
                        f"# {slug}\n"
                        f"# Source: {href}\n"
                        f"# Book: {title} | License: {license_}\n\n"
                    )
                    out.write_text(header + body, encoding="utf-8")
                    ok += 1
                    log.info(f"[ok] {code} {slug} ({len(body)} chars)")
            else:
                log.warning(f"[skip] {code} {slug} 正文过短({len(body)} chars)，仅递归子页")
        except Exception as e:
            fail += 1
            log.error(f"[fail] {code} {slug} -> {e}")
        time.sleep(delay)

    log.info(f"[done] ok={ok} skip={skip} fail={fail}，共访问 {len(visited)} 页 → {outdir}")


if __name__ == "__main__":
    setup_logging()
    sys.exit(main())
